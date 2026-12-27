"""LLM 호출 계층(추출기·Agent 공용): Gemini 클라이언트, 재시도, 할당량·예산 처리.

- 다른 코드는 LLMClient 프로토콜(generate)만 쓴다. 테스트는 가짜 클라이언트나 send 함수를 넣어 실제 API를 부르지 않는다.
- 재시도 횟수 = 첫 요청 실패 후 다시 보내는 횟수(기본 3, 총 4회 시도). 429(분당 한도)·5xx·408·타임아웃·연결 오류만 재시도.
  서버가 알려준 대기 시간(RetryInfo)이 있으면 따른다. 400·401·403·404는 재시도하지 않는다.
- 하루 할당량 소진(429 + PerDay)은 QuotaExhausted로 실행 전체를 멈춘다.
- 예산: 실행 1회 상한과 단계 전체 상한을 넘으면 요청을 보내지 않는다(BudgetExceeded).
  모든 요청 시도는 storage/llm_calls.jsonl에 기록한다(시각·모델·결과·토큰 수만, API 키·본문은 기록하지 않음).
- SDK 자체 재시도는 끈다(attempts=1). 재시도 판단은 이 모듈만 한다.
- 구조화 출력(JSON 스키마)만 쓰고 도구(Function Calling·검색)는 넘기지 않는다. temperature 0.
"""

from __future__ import annotations

import json
import re
import time as _time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

RETRYABLE_CODES = {408, 429, 500, 502, 503, 504}
OK_FINISH = {"STOP", "MAX_TOKENS", "FINISH_REASON_UNSPECIFIED", None}


class LLMError(Exception):
    kind = "llm_error"


class QuotaExhausted(LLMError):
    kind = "quota_exhausted"


class BudgetExceeded(LLMError):
    kind = "budget_exceeded"


class TransientError(LLMError):
    kind = "api_unavailable"


class PermanentError(LLMError):
    kind = "api_rejected"


class BlockedResponse(LLMError):
    kind = "blocked"


@dataclass
class LLMResponse:
    text: str | None
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    finish_reason: str | None = None


@dataclass
class FunctionCall:
    name: str
    args: dict[str, Any]
    id: str | None = None


@dataclass
class ChatResponse:
    """대화형 호출 결과. raw는 SDK의 모델 응답 Content(다음 요청에 그대로 돌려줘야 하는 서명 포함)."""

    calls: list[FunctionCall]
    text: str | None
    model: str
    raw: Any = None
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    finish_reason: str | None = None


class LLMClient(Protocol):
    model: str

    def generate(self, system: str, user: str, schema: type) -> LLMResponse: ...


class CallBudget:
    """API 요청 시도 수 상한. 단계 전체 사용량은 사용 기록 파일의 request 줄 수로 센다(재시작해도 유지).

    재시도·연결 확인·합성 사례 평가 등 모든 요청 시도가 같은 기록 파일을 쓰므로 모두 상한에 포함된다.
    """

    def __init__(self, per_run: int, total: int, log_path: Path | None):
        self.per_run, self.total, self.log_path = per_run, total, log_path
        self.used_run = 0
        self.used_before = self._count()

    def _count(self) -> int:
        if self.log_path is None or not self.log_path.is_file():
            return 0
        n = 0
        with open(self.log_path, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    kind = json.loads(line).get("type", "request")
                except ValueError:
                    kind = "request"  # 깨진 줄도 요청으로 센다(보수적)
                n += kind == "request"
        return n

    @property
    def used_total(self) -> int:
        return self.used_before + self.used_run

    def reserve(self) -> None:
        if self.used_run >= self.per_run:
            raise BudgetExceeded(f"max_calls_per_run({self.per_run})")
        if self.used_total >= self.total:
            raise BudgetExceeded(f"call_budget({self.total})")
        self.used_run += 1
        # 요청을 보내기 전에 기록한다. 실행이 중간에 죽어도 보낸 요청은 전체 상한에 반영된다.
        self._write({"type": "request", "n_total": self.used_total})

    def record(self, entry: dict[str, Any]) -> None:
        """요청 결과 기록(상한 계산에는 쓰지 않음)."""
        self._write({"type": "result", **entry})

    def _write(self, entry: dict[str, Any]) -> None:
        if self.log_path is None:
            return
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **entry}
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _retry_delay(details: Any) -> float | None:
    m = re.search(r"retryDelay['\"]?\s*[:=]\s*['\"]?(\d+(?:\.\d+)?)s", str(details))
    return float(m.group(1)) if m else None


def classify(exc: BaseException) -> tuple[str, float | None]:
    """('quota_daily' | 'retryable' | 'permanent', 서버가 알려준 대기 시간)"""
    try:
        import httpx
        from google.genai import errors as genai_errors
    except ImportError:  # pragma: no cover
        httpx = genai_errors = None  # type: ignore[assignment]
    if genai_errors is not None and isinstance(exc, genai_errors.APIError):
        code = int(exc.code or 0)
        details = exc.details
        if code == 429 and re.search(r"PerDay", str(details)):
            return "quota_daily", None
        if code in RETRYABLE_CODES:
            return "retryable", _retry_delay(details)
        return "permanent", None
    if httpx is not None and isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
        return "retryable", None
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return "retryable", None
    return "permanent", None


def _error_label(exc: BaseException) -> str:
    code = getattr(exc, "code", None)
    return f"{type(exc).__name__}({code})" if code else type(exc).__name__


@dataclass
class GeminiClient:
    """google-genai SDK를 감싼 클라이언트. send를 넣으면 SDK 대신 그 함수를 부른다(테스트용)."""

    api_key: str | None
    model: str
    timeout: float = 60.0
    min_interval: float = 4.5
    retries: int = 3
    budget: CallBudget = field(default_factory=lambda: CallBudget(40, 100, None))
    send: Callable[[str, str, type], LLMResponse] | None = None
    send_chat: Callable[..., ChatResponse] | None = None
    sleep: Callable[[float], None] = _time.sleep
    clock: Callable[[], float] = _time.monotonic
    base_backoff: float = 2.0
    max_backoff: float = 60.0
    _last: float | None = field(default=None, init=False, repr=False)
    _sdk: Any = field(default=None, init=False, repr=False)

    def __repr__(self) -> str:  # API 키 노출 방지
        return f"GeminiClient(model={self.model!r}, api_key={'set' if self.api_key else 'missing'})"

    def _sdk_send(self, system: str, user: str, schema: type) -> LLMResponse:
        from google.genai import types

        if not self.api_key:
            raise PermanentError("GEMINI_API_KEY가 설정되지 않았습니다(.env 확인).")
        r = self._client().models.generate_content(
            model=self.model, contents=user,
            config=types.GenerateContentConfig(
                system_instruction=system, temperature=0, candidate_count=1,
                response_mime_type="application/json", response_schema=schema,
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True)))
        finish = None
        if r.candidates:
            fr = r.candidates[0].finish_reason
            finish = getattr(fr, "name", fr)
        else:
            block = getattr(getattr(r, "prompt_feedback", None), "block_reason", None)
            finish = f"PROMPT_BLOCKED:{getattr(block, 'name', block)}"
        u = r.usage_metadata
        try:
            text = r.text
        except Exception:  # 차단 등으로 텍스트가 없을 때
            text = None
        return LLMResponse(text=text, model=self.model,
                           input_tokens=(u.prompt_token_count or 0) if u else 0,
                           output_tokens=(u.candidates_token_count or 0) if u else 0,
                           thinking_tokens=(u.thoughts_token_count or 0) if u else 0,
                           finish_reason=finish)

    def _pace(self) -> None:
        if self._last is not None:
            wait = self.min_interval - (self.clock() - self._last)
            if wait > 0:
                self.sleep(wait)
        self._last = self.clock()

    def _call(self, fn: Callable[[], Any], deadline: float | None = None) -> Any:
        """재시도·상한·기록 공통 처리. deadline(clock 기준)을 넘길 재시도는 하지 않는다."""
        for attempt in range(self.retries + 1):
            if deadline is not None and self.clock() >= deadline:
                raise TransientError("deadline_exceeded")
            self.budget.reserve()
            self._pace()
            try:
                resp = fn()
            except LLMError as e:
                self.budget.record({"model": self.model, "attempt": attempt + 1, "status": e.kind})
                raise
            except Exception as e:  # noqa: BLE001 - 분류 후 다시 올린다
                kind, delay = classify(e)
                self.budget.record({"model": self.model, "attempt": attempt + 1,
                                    "status": f"error:{_error_label(e)}"})
                if kind == "quota_daily":
                    raise QuotaExhausted(_error_label(e)) from None
                if kind == "retryable" and attempt < self.retries:
                    backoff = min(self.max_backoff, max(self.base_backoff * (2 ** attempt), delay or 0))
                    if deadline is not None and self.clock() + backoff >= deadline:
                        raise TransientError(f"{_error_label(e)}; deadline_exceeded") from None
                    self.sleep(backoff)
                    continue
                if kind == "retryable":
                    raise TransientError(f"{_error_label(e)} after {attempt + 1} attempts") from None
                raise PermanentError(_error_label(e)) from None
            self.budget.record({"model": self.model, "attempt": attempt + 1, "status": "ok",
                                "finish_reason": resp.finish_reason, "input_tokens": resp.input_tokens,
                                "output_tokens": resp.output_tokens, "thinking_tokens": resp.thinking_tokens})
            if resp.finish_reason not in OK_FINISH:
                raise BlockedResponse(str(resp.finish_reason))
            return resp
        raise AssertionError("unreachable")  # pragma: no cover

    def generate(self, system: str, user: str, schema: type) -> LLMResponse:
        send = self.send or self._sdk_send
        return self._call(lambda: send(system, user, schema))

    def chat(self, system: str, history: list[dict[str, Any]], tools: list[dict[str, Any]],
             allowed: list[str] | None = None, deadline: float | None = None) -> ChatResponse:
        """도구 호출 대화 1회.

        history: [{role: user, text} | {role: model, calls, text, raw} | {role: tool, results: [{id, name, response}]}]
        tools: [{name, description, parameters(JSON Schema)}]. 항상 함수를 부르게 하고(모드 ANY), allowed를 주면
        그 함수만 부를 수 있다. SDK의 자동 함수 실행·자동 재시도는 끈다(도구 실행은 호출한 쪽, 재시도는 _call).
        """
        send = self.send_chat or self._sdk_chat
        return self._call(lambda: send(system, history, tools, allowed), deadline)

    def _client(self) -> Any:
        from google import genai
        from google.genai import types

        if not self.api_key:
            raise PermanentError("GEMINI_API_KEY가 설정되지 않았습니다(.env 확인).")
        if self._sdk is None:
            self._sdk = genai.Client(api_key=self.api_key, http_options=types.HttpOptions(
                timeout=int(self.timeout * 1000), retry_options=types.HttpRetryOptions(attempts=1)))
        return self._sdk

    def _sdk_chat(self, system: str, history: list[dict[str, Any]], tools: list[dict[str, Any]],
                  allowed: list[str] | None) -> ChatResponse:
        from google.genai import types

        client = self._client()
        contents = []
        for h in history:
            if h["role"] == "user":
                contents.append(types.Content(role="user", parts=[types.Part.from_text(text=h["text"])]))
            elif h["role"] == "model":
                if h.get("raw") is not None:
                    contents.append(h["raw"])  # 모델 응답 원형(서명 포함)을 그대로 돌려준다
                else:
                    parts = [types.Part(function_call=types.FunctionCall(name=c["name"], args=c["args"],
                                                                         id=c.get("id")))
                             for c in h.get("calls", [])]
                    if h.get("text"):
                        parts.insert(0, types.Part.from_text(text=h["text"]))
                    contents.append(types.Content(role="model", parts=parts))
            elif h["role"] == "tool":
                parts = [types.Part(function_response=types.FunctionResponse(
                    name=r["name"], response=r["response"], id=r.get("id"))) for r in h["results"]]
                contents.append(types.Content(role="user", parts=parts))
        decls = [types.FunctionDeclaration(name=t["name"], description=t["description"],
                                           parameters_json_schema=t["parameters"]) for t in tools]
        cfg = types.GenerateContentConfig(
            system_instruction=system, temperature=0, candidate_count=1,
            tools=[types.Tool(function_declarations=decls)],
            tool_config=types.ToolConfig(function_calling_config=types.FunctionCallingConfig(
                mode="ANY", allowed_function_names=allowed)),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))
        r = client.models.generate_content(model=self.model, contents=contents, config=cfg)
        finish, raw, calls, texts = None, None, [], []
        if r.candidates:
            cand = r.candidates[0]
            finish = getattr(cand.finish_reason, "name", cand.finish_reason)
            raw = cand.content
            for part in (cand.content.parts or []) if cand.content else []:
                if part.function_call is not None:
                    calls.append(FunctionCall(part.function_call.name, dict(part.function_call.args or {}),
                                              part.function_call.id))
                elif part.text and not getattr(part, "thought", False):
                    texts.append(part.text)
        else:
            block = getattr(getattr(r, "prompt_feedback", None), "block_reason", None)
            finish = f"PROMPT_BLOCKED:{getattr(block, 'name', block)}"
        u = r.usage_metadata
        return ChatResponse(calls=calls, text="".join(texts) or None, model=self.model, raw=raw,
                            input_tokens=(u.prompt_token_count or 0) if u else 0,
                            output_tokens=(u.candidates_token_count or 0) if u else 0,
                            thinking_tokens=(u.thoughts_token_count or 0) if u else 0, finish_reason=finish)


def client_from_settings(settings: Any, **kw: Any) -> GeminiClient:
    budget = CallBudget(settings.max_calls_per_run, settings.call_budget, settings.usage_log)
    return GeminiClient(api_key=settings.api_key, model=settings.model, timeout=settings.timeout,
                        min_interval=settings.min_interval, budget=budget, **kw)
