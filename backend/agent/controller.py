"""Agent Controller: Gemini Function Calling 반복 실행.

흐름: 사용자 질문 → Gemini(도구 명세) → 함수 호출 요청 → 입력 검증 → 중복 확인 → 도구 실행(읽기 전용 DB)
→ 결과 전달 → (반복) → final_answer → 근거 검증 → 카드 구성.

안전장치: 질문당 LLM 호출·도구 호출 상한, 질문당 시간 제한(재시도도 기한 안에서만), 같은 호출 재실행 금지,
API 호출 상한(CallBudget, 재시작해도 유지), SDK 자동 함수 실행·자동 재시도 끔(GeminiClient).
비정상 종료(한도·시간·API 오류) 때는 이번 질문의 대화 기록을 세션에 남기지 않는다.
trace에는 실제 실행 기록(도구명·검증된 입력·결과 요약·소요 시간)만 남긴다. 사용자 조건 값과 모델 문장·내부 추론은 남기지 않는다.
"""

from __future__ import annotations

import json
import re
import time as _time
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from backend.agent.answer import FinalAnswer, _digits, build_card, ground_dates, ground_mentions, sanitize
from backend.agent.clock import ReferenceClock
from backend.agent.intent import profile_expressible, self_terms
from backend.agent.profile import UserProfile
from backend.agent.prompts import FINAL_DECLARATION, PROMPT_VERSION, build_system, wrap_tool_result
from backend.agent.tools import TOOL_DECLARATIONS, ToolContext, keyword_score, load_views, resolve, run_tool
from backend.llm.client import LLMError

HISTORY_TURNS = 4
ALL_DECLARATIONS = TOOL_DECLARATIONS + [FINAL_DECLARATION]
# 결과가 사용자 조건에 따라 달라지는 도구(지원 판정 포함). 조건이 바뀌면 같은 입력이라도 다시 실행하고,
# 이전 조건으로 얻은 결과는 대화 기록에서 '이전 조건 기준(무효)'으로 바꿔 모델에 넘긴다.
ELIG_NOTE = "지원 가능 여부는 각 공지 카드의 판정(규칙 엔진 결과)을 확인해 주세요."
PROFILE_DEPENDENT = ("check_eligibility", "search_notices", "get_notice_detail")


def profile_sig(profile: UserProfile) -> str:
    return profile.model_dump_json(exclude_none=True, exclude_defaults=True)


def mark_stale(entries: list[dict[str, Any]], profile: UserProfile) -> list[dict[str, Any]]:
    """다른 사용자 조건으로 얻은 도구 결과를 '이전 조건 기준(무효)'으로 바꾼 사본(원본 기록은 그대로)."""
    sig = profile_sig(profile)
    out = []
    for h in entries:
        if h["role"] == "tool" and any(r.get("profile_sig") not in (None, sig) for r in h["results"]):
            h = {**h, "results": [_stale_result(r) if r.get("profile_sig") not in (None, sig) else r
                                  for r in h["results"]]}
        out.append(h)
    return out


def _stale_result(r: dict[str, Any]) -> dict[str, Any]:
    return {"id": r.get("id"), "name": r["name"], "response": wrap_tool_result({
        "stale_profile": True,
        "message": "이전 사용자 조건으로 얻은 결과라 지금은 쓸 수 없음(조건이 바뀜). 지원 판정·검색이 필요하면 도구를 다시 호출하세요."})}


@dataclass
class AgentSession:
    """세션 메모리(서버 메모리에만 둔다. DB·파일에 저장하지 않음)."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    profile: UserProfile = field(default_factory=UserProfile)
    turns: list[list[dict[str, Any]]] = field(default_factory=list)
    user_texts: list[str] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)

    def history(self, profile: UserProfile | None = None) -> list[dict[str, Any]]:
        """최근 대화 기록. 지금(profile)과 다른 사용자 조건으로 얻은 도구 결과(지원 판정 등)는 무효 표시로 바꾼다."""
        return mark_stale([h for t in self.turns[-HISTORY_TURNS:] for h in t], profile or self.profile)


@dataclass
class AgentResult:
    status: str  # ok | limit | timeout | llm_error
    message: str
    cards: list[dict[str, Any]]
    follow_up_questions: list[str]
    reference: dict[str, Any]
    trace: list[dict[str, Any]]
    usage: dict[str, int]
    grounding: dict[str, Any]
    profile_fields: list[str]
    model: str | None = None
    prompt_version: str = PROMPT_VERSION
    coverage: dict[str, Any] | None = None  # 마지막 검색의 전체 건수와 실제 표시 건수(코드가 구성)

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass
class AgentConfig:
    enabled_sources: list[str]
    clock: ReferenceClock
    school_names: tuple[str, ...]
    max_llm_calls: int = 6
    max_tool_calls: int = 8
    turn_timeout: float = 60.0


MAX_ZERO_RESULT_SEARCHES = 2  # 결과 0건 검색 1번 + 조건 완화 재검색 1번
_COMPLETE_CLAIM = re.compile(r"모두|전부|전체|빠짐없이|모든")


def _zero_searches(trace: list[dict[str, Any]]) -> int:
    return sum(1 for t in trace if t.get("name") == "search_notices" and t.get("status") == "ok"
               and t.get("summary", {}).get("total_matched") == 0)


def _searched_ids(trace: list[dict[str, Any]]) -> set[str]:
    return {i for t in trace if t.get("name") == "search_notices" and t.get("status") == "ok"
            for i in t.get("summary", {}).get("notice_ids", [])}


def _card_digits(card: dict[str, Any]) -> set[str]:
    """카드(코드가 DB로 채운 검증된 정보)의 숫자. LLM이 쓴 추천 이유는 넣지 않는다.
    분석이 최신이 아니면(오래됨·실패·없음) 공지 ID와 제목의 숫자만."""
    if card.get("analysis_state") != "fresh":
        return _digits(card["notice_id"]) | _digits(card.get("title") or "")
    elig = {k: v for k, v in (card.get("eligibility") or {}).items() if k != "engine_version"}
    info = {k: card.get(k) for k in _CARD_INFO_KEYS} | {"eligibility": elig}
    return _digits(json.dumps(info, ensure_ascii=False, default=str))


# 숫자 근거로 쓰는 카드 항목(공지 정보). 링크 주소·엔진 버전·LLM 추천 이유는 넣지 않는다.
_CARD_INFO_KEYS = ("notice_id", "title", "period", "required_documents", "apply_method", "capacity")


def _last_search(trace: list[dict[str, Any]]) -> dict[str, Any] | None:
    for t in reversed(trace):
        if t.get("name") == "search_notices" and t.get("status") == "ok" and "total_matched" in t.get("summary", {}):
            return t["summary"]
    return None


FALLBACK = {
    "limit": "요청을 처리하는 중 호출 한도에 도달해 답변을 마치지 못했습니다. 질문을 조금 더 구체적으로 다시 해 주세요.",
    "timeout": "요청 처리 시간이 제한(60초)을 넘어 중단했습니다. 잠시 후 다시 시도해 주세요.",
    "llm_error": "AI 응답을 받지 못해 답변을 만들 수 없습니다. 확인되지 않은 정보는 제공하지 않습니다.",
}


MAX_CARDS = 10
SUPPLEMENT_REASON = "말씀하신 본인 조건과 직접 관련이 없는 일반 공지로, 검색 결과에서 함께 표시합니다."


def supplement_note(n: int) -> str:
    """코드가 일반 공지를 카드에 더했을 때의 안내(코드가 만든 문장)."""
    return f"말씀하신 본인 조건과 직접 관련이 없는 일반 공지 {n}건도 함께 표시합니다."


def relaxed_note(terms: list[str]) -> str:
    """검색을 좁히지 않은 본인 자격 안내(코드가 만든 문장)."""
    quoted = "·".join(f"'{t}'" for t in terms)
    return (f"말씀하신 {quoted}은(는) 본인 조건으로 보고 검색 결과를 그 낱말로 좁히지 않았습니다. "
            "그 조건이 지원 자격에 있는 공지는 판정을 보류할 수 있으니 카드의 지원 자격을 확인해 주세요. "
            "그 조건을 대상으로 하는 공지만 원하시면 '○○ 대상'처럼 말씀해 주세요.")


def _summary(name: str, result: dict[str, Any]) -> dict[str, Any]:
    if "error" in result:
        return {"error": result["error"]}
    if result.get("duplicate"):
        return {"duplicate": True}
    if name == "search_notices":
        out = {"total_matched": result["total_matched"], "returned": result["returned"],
               "notice_ids": [r["notice_id"] for r in result["results"]]}
        if result.get("relaxed_terms"):  # 낱말 자체는 사용자 조건 값일 수 있어 종류별 개수만 남긴다
            kinds = [r["as"] for r in result["relaxed_terms"]]
            out["relaxed_terms"] = {k: kinds.count(k) for k in sorted(set(kinds))}
        return out
    if name == "get_notice_detail":
        return {"notice_id": result["notice_id"], "analysis_state": result["analysis_state"],
                "status": result["period"]["status"]}
    if name == "check_eligibility":
        return {"notice_id": result["notice_id"], "verdict": result["verdict"], "reliable": result["reliable"]}
    if name == "set_user_profile":
        return {"saved_fields": result["saved_fields"], "rejected_fields": sorted(result["rejected"])}
    return {}


def _ids_in(result: dict[str, Any]) -> set[str]:
    ids = set()
    if isinstance(result.get("notice_id"), str):
        ids.add(result["notice_id"])
    for r in result.get("results", []) or []:
        ids.add(r["notice_id"])
    return ids


class Agent:
    def __init__(self, client: Any, session_provider: Callable[[], AbstractContextManager[Session]],
                 config: AgentConfig, monotonic: Callable[[], float] = _time.monotonic):
        self.client = client
        self.session_provider = session_provider
        self.config = config
        self.mono = monotonic

    def run(self, sess: AgentSession, message: str, profile_form: dict[str, Any] | None = None) -> AgentResult:
        cfg = self.config
        t0 = self.mono()
        deadline = t0 + cfg.turn_timeout
        if profile_form:  # 화면 입력값: 사용자가 직접 입력한 값
            sess.profile = sess.profile.merged(UserProfile.model_validate(profile_form))
        sess.user_texts.append(message)
        turn: list[dict[str, Any]] = [{"role": "user", "text": message}]
        trace: list[dict[str, Any]] = []
        usage = {"llm_calls": 0, "tool_calls": 0, "input_tokens": 0, "output_tokens": 0}
        corpus = [message, json.dumps(cfg.clock.describe(), ensure_ascii=False)]
        seen_calls: dict[str, dict[str, Any]] = {}
        final: FinalAnswer | None = None
        status = "limit"
        model_name = getattr(self.client, "model", None)

        with self.session_provider() as db:
            ctx = ToolContext(session=db, enabled_sources=cfg.enabled_sources, clock=cfg.clock,
                              school_names=cfg.school_names, profile=sess.profile, user_texts=sess.user_texts,
                              interpret_terms=True)
            mock = any(v.is_mock for v in load_views(db, cfg.enabled_sources))
            while usage["llm_calls"] < cfg.max_llm_calls:
                if self.mono() >= deadline:
                    status = "timeout"
                    break
                force_final = (usage["llm_calls"] == cfg.max_llm_calls - 1 or usage["tool_calls"] >= cfg.max_tool_calls
                               or any(t.get("summary", {}).get("error") == "search_retry_limit" for t in trace))
                system = build_system(school=cfg.school_names[0], clock_label=cfg.clock.describe()["label"],
                                      mock=mock, profile_fields=ctx.profile.provided())
                started = self.mono()
                try:
                    resp = self.client.chat(system, sess.history(ctx.profile) + mark_stale(turn, ctx.profile), ALL_DECLARATIONS,
                                            allowed=["final_answer"] if force_final else None, deadline=deadline)
                except LLMError as e:
                    usage["llm_calls"] += 1
                    trace.append({"step": len(trace) + 1, "type": "llm", "status": f"error:{e.kind}",
                                  "duration_ms": int((self.mono() - started) * 1000)})
                    status = "timeout" if "deadline" in str(e) else "llm_error"
                    break
                usage["llm_calls"] += 1
                usage["input_tokens"] += resp.input_tokens
                usage["output_tokens"] += resp.output_tokens
                trace.append({"step": len(trace) + 1, "type": "llm", "status": "ok", "finish_reason": resp.finish_reason,
                              "requested": [c.name for c in resp.calls], "forced_final": force_final,
                              "input_tokens": resp.input_tokens, "output_tokens": resp.output_tokens,
                              "duration_ms": int((self.mono() - started) * 1000)})
                turn.append({"role": "model", "raw": resp.raw, "text": resp.text,
                             "calls": [{"name": c.name, "args": c.args, "id": c.id} for c in resp.calls]})
                if not resp.calls:  # 함수 호출 없이 글만 낸 경우: 근거 검증 후 안내 문장으로만 쓴다
                    final = FinalAnswer(message=(resp.text or "")[:2000])
                    status = "ok"
                    break
                results = []
                for c in resp.calls:
                    if c.name == "final_answer":
                        try:
                            final = FinalAnswer.model_validate(c.args or {})
                        except ValidationError:
                            results.append({"id": c.id, "name": c.name, "response": wrap_tool_result(
                                {"error": "invalid_final_answer", "message": "message(문자열)가 필요함"})})
                            continue
                        results.append({"id": c.id, "name": c.name, "response": {"ok": True}})
                        continue
                    if final is not None:
                        results.append({"id": c.id, "name": c.name,
                                        "response": wrap_tool_result({"error": "ignored_after_final"})})
                        continue
                    results.append(self._tool(ctx, c, usage, seen_calls, corpus, trace, sess, deadline))
                turn.append({"role": "tool", "results": results})
                if final is not None:
                    status = "ok"
                    break
            sess.profile = ctx.profile

            if final is None:
                # 비정상 종료: 이번 질문의 대화 기록은 남기지 않는다(다음 요청의 형식 오류 방지)
                trace.append({"step": len(trace) + 1, "type": "final", "status": status})
                return AgentResult(status=status, message=FALLBACK[status], cards=[], follow_up_questions=[],
                                   reference=cfg.clock.describe(), trace=trace, usage=usage,
                                   grounding={"dropped_notice_ids": [], "removed_sentences": []},
                                   profile_fields=sess.profile.provided(), model=model_name)
            sess.turns.append(turn)
            return self._finish(ctx, sess, final, corpus, trace, usage, model_name)

    def _tool(self, ctx: ToolContext, c: Any, usage: dict[str, int], seen_calls: dict[str, dict[str, Any]],
              corpus: list[str], trace: list[dict[str, Any]], sess: AgentSession, deadline: float) -> dict[str, Any]:
        cfg = self.config
        started = self.mono()
        key = c.name + ":" + json.dumps(c.args or {}, ensure_ascii=False, sort_keys=True)
        if c.name in PROFILE_DEPENDENT:  # 사용자 조건이 바뀌면 같은 입력이라도 다른 호출이다(이전 판정 재사용 금지)
            key += "|" + profile_sig(ctx.profile)
        entry: dict[str, Any] = {"step": len(trace) + 1, "type": "tool", "name": c.name}
        if self.mono() >= deadline:
            result, clean = {"error": "turn_timeout"}, None
        elif usage["tool_calls"] >= cfg.max_tool_calls:
            result, clean = {"error": "tool_call_limit", "message": "도구 호출 한도 도달. final_answer로 답하세요."}, None
        elif c.name == "search_notices" and _zero_searches(trace) >= MAX_ZERO_RESULT_SEARCHES:
            usage["tool_calls"] += 1
            result, clean = {"error": "search_retry_limit",
                             "message": "결과 0건 검색 뒤 재검색 1회를 이미 사용함. 결과 없음으로 final_answer를 내라."}, None
        elif key in seen_calls and c.name != "set_user_profile":
            usage["tool_calls"] += 1
            result, clean = {"duplicate": True, "message": "같은 입력으로 이미 호출함. 이전 결과를 사용하세요.",
                             "previous": seen_calls[key]}, None
        else:
            usage["tool_calls"] += 1
            try:
                result, clean = run_tool(ctx, c.name, c.args or {})
            except Exception as e:  # noqa: BLE001 - 도구 오류는 오류 결과로 돌려준다
                result, clean = {"error": "tool_failed", "message": type(e).__name__}, None
            if "error" not in result:
                seen_calls[key] = result
        if clean is not None:
            entry["args"] = clean
        entry["status"] = "error" if "error" in result else "ok"
        entry["summary"] = _summary(c.name, result)
        entry["duration_ms"] = int((self.mono() - started) * 1000)
        trace.append(entry)
        if "error" not in result:
            corpus.append(json.dumps(result, ensure_ascii=False, default=str))
            sess.seen |= _ids_in(result)
        out = {"id": c.id, "name": c.name, "response": wrap_tool_result(result)}
        if c.name in PROFILE_DEPENDENT:
            out["profile_sig"] = profile_sig(ctx.profile)  # 어떤 사용자 조건으로 얻은 결과인지(모델에는 보내지 않음)
        return out

    def _supplement_general(self, ctx: ToolContext, sess: AgentSession, trace: list[dict[str, Any]],
                            cards: list[dict[str, Any]], reasons: list[str | None], used: set[str]) -> int:
        """본인 자격을 말한 것만으로 그 자격과 관계없는 일반 공지가 추천에서 빠지지 않게 한다(최소 안전장치).

        이번 발화에서 코드가 사용자 조건 칸에 없는 본인 자격 낱말을 찾았고(필수 조건으로 말한 낱말은 제외), 이번 질문의 마지막 검색 결과에
        그 낱말이 없는 공지가 카드에 없으면, 검색 순서대로 카드 뒤에 더한다. 검색 결과(필수 조건을 만족한 공지)만 쓰고,
        규칙 엔진이 지원 불가로 판정한 공지는 더하지 않으며, 카드 상한(10)을 넘기지 않는다. 더한 건수를 돌려준다.
        """
        # 사용자 조건 칸으로 나타낼 수 있는 자격(학과·학년·재학 등)은 규칙 엔진이 카드에서 판정하므로 대상이 아니다.
        # 칸이 없는 자격(소득 등)만: 모델이 그 자격을 선호 조건처럼 써서 일반 공지를 모두 빼는 것을 막는다.
        found = self_terms(ctx.user_texts[-1] if ctx.user_texts else "")
        terms = list(dict.fromkeys([t for t in found if not profile_expressible(t)] + ctx.relaxed_self_terms))
        last = _last_search(trace)
        if not terms or last is None:
            return 0
        added = 0
        for nid in last["notice_ids"]:
            if len(cards) >= MAX_CARDS:
                break
            v = resolve(ctx.session, self.config.enabled_sources, nid)
            if v is None or v.key in used or v.key not in sess.seen:
                continue
            if any(keyword_score(v, [t.lower()]) for t in terms):
                continue  # 본인 자격 낱말이 있는 공지(자격 맞춤 공지)는 모델의 선택을 따른다
            card = build_card(ctx, v, None)
            if card["eligibility"]["verdict"] == "ineligible":
                continue
            used.add(v.key)
            card["_supplemented"] = True  # 이유는 코드 문장이라 LLM 문장 검사를 거치지 않는다(아래에서 채움)
            cards.append(card)
            reasons.append(None)
            added += 1
        return added

    def _finish(self, ctx: ToolContext, sess: AgentSession, final: FinalAnswer, corpus: list[str],
                trace: list[dict[str, Any]], usage: dict[str, int], model_name: str | None) -> AgentResult:
        cfg = self.config
        titles = {v.key: v.notice.title for v in load_views(ctx.session, cfg.enabled_sources)}
        # 1) 카드: 이 세션에서 도구 결과로 확인한 공지만, 지금 DB에서 다시 읽어 구성한다
        dropped, cards, reasons, used = [], [], [], set()
        for r in final.recommendations:
            v = resolve(ctx.session, cfg.enabled_sources, r.notice_id)
            if v is None or v.key not in sess.seen:
                dropped.append(r.notice_id)
                continue
            if v.key in used:
                continue
            used.add(v.key)
            cards.append(build_card(ctx, v, None))
            reasons.append(r.reason)
        supplemented = self._supplement_general(ctx, sess, trace, cards, reasons, used) if cards else 0
        # 2) 문장 숫자 검사의 근거: 이번 질문의 도구 결과·사용자 메시지 + 이번 답변 카드의 검증된 정보.
        #    이전 질문에서 조회한 공지를 후속 질문에서 다시 안내할 수 있게 하되, 세션의 숫자 전체가 아니라
        #    지금 카드로 보여 주는 공지의 정보(현재 DB 기준)만 인정한다. 분석이 오래됐거나 실패한 공지는
        #    공지 ID·제목의 숫자만 인정한다(바뀐 원문의 옛 분석 값을 문장으로 확정하지 않음).
        digits = set().union(*(_digits(x) for x in corpus), *(_card_digits(c) for c in cards))

        def check(text: str, own: dict[str, Any] | None = None) -> tuple[str, list[dict[str, str]]]:
            t1, r1 = sanitize(text, digits)
            t2, r2 = ground_mentions(t1, titles, sess.seen)  # 결과에 없는 공지를 언급한 문장 제거
            t3, r3 = ground_dates(t2, cards, own)  # 언급한 공지의 신청 기간과 다른 날짜를 말한 문장 제거
            return t3, r1 + r2 + r3
        message, removed = check(final.message)
        if cards and any(r["why"].startswith("지원 가능 여부 단정") for r in removed):
            # 판정을 단정한 문장을 지운 자리에는 코드가 만든 안내만 넣는다(LLM 문장은 엔진 판정을 대신하지 못함)
            message = (message + " " + ELIG_NOTE).strip()
        for card, raw in zip(cards, reasons):
            if card.pop("_supplemented", False):
                card["reason"] = SUPPLEMENT_REASON
                continue
            reason, rm = check(raw, card)
            removed += rm
            card["reason"] = reason or None
        follow = []
        for q in final.follow_up_questions:
            q2, rm = check(q)
            removed += rm
            if q2:
                follow.append(q2)
        coverage = None
        last = _last_search(trace)
        multi = False
        if last is not None:
            shown_ids = {c["notice_id"] for c in cards}
            complete = (last["total_matched"] == last["returned"] and set(last["notice_ids"]) <= shown_ids)
            coverage = {"total_matched": last["total_matched"], "shown": len(cards), "complete": complete}
            # 카드가 마지막 검색 밖(앞선 검색·조회)에서도 나왔으면 마지막 검색 건수로 '전체'를 말할 수 없다
            multi = bool(cards) and not shown_ids <= set(last["notice_ids"])
            if cards and (not complete or multi):  # 일부만 보여 주면서 '전체·모두'라고 안내하는 문장은 지운다
                kept = []
                for snt in re.split(r"(?<=[.!?。])\s+|\n+", message):
                    if snt.strip() and _COMPLETE_CLAIM.search(snt):
                        removed.append({"sentence": snt.strip(), "why": "일부만 표시했는데 전체라고 안내"})
                    elif snt.strip():
                        kept.append(snt.strip())
                message = " ".join(kept)
        if not message:
            message = "아래 카드의 공지 정보를 확인해 주세요." if cards else "조건에 맞는 공지를 찾지 못했습니다."
        if ctx.relaxed_self_terms:
            message = (message + " " + relaxed_note(ctx.relaxed_self_terms)).strip()
        if supplemented:
            message = (message + " " + supplement_note(supplemented)).strip()
        if coverage and cards:
            if multi:
                n_all = len(_searched_ids(trace) | {c["notice_id"] for c in cards})
                line = f"검색·조회로 확인한 공지 {n_all}건 중 {coverage['shown']}건을 표시합니다."
            elif coverage["complete"]:
                line = f"검색 결과 {coverage['total_matched']}건을 모두 표시합니다."
            else:
                line = f"검색 결과 {coverage['total_matched']}건 중 {coverage['shown']}건을 표시합니다."
            message = f"{line}\n{message}"
        trace.append({"step": len(trace) + 1, "type": "final", "status": "ok",
                      "recommended": [c["notice_id"] for c in cards], "dropped_notice_ids": dropped,
                      "supplemented": supplemented,
                      "removed_sentences": len(removed)})
        return AgentResult(status="ok", message=message, cards=cards, follow_up_questions=follow,
                           reference=cfg.clock.describe(), trace=trace, usage=usage,
                           grounding={"dropped_notice_ids": dropped, "removed_sentences": removed},
                           profile_fields=sess.profile.provided(), model=model_name, coverage=coverage)


def agent_from_settings(settings: Any, enabled_sources: list[str], client: Any | None = None) -> Agent:
    from backend.db.session import readonly_session
    from backend.llm.client import CallBudget, GeminiClient

    if client is None:
        client = GeminiClient(api_key=settings.api_key, model=settings.model, timeout=settings.request_timeout,
                              min_interval=settings.min_interval,
                              budget=CallBudget(settings.max_calls_per_run, settings.call_budget, settings.usage_log))
    cfg = AgentConfig(enabled_sources=enabled_sources, clock=ReferenceClock.from_settings(settings),
                      school_names=settings.school_names, max_llm_calls=settings.max_llm_calls_per_turn,
                      max_tool_calls=settings.max_tool_calls_per_turn, turn_timeout=settings.turn_timeout)
    return Agent(client, readonly_session, cfg)
