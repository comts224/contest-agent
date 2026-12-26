"""Gemini 클라이언트의 재시도·할당량·예산 처리(오류 주입, 실제 API 호출 없음)."""

import json

import httpx
import pytest
from google.genai import errors as genai_errors

from backend import config
from backend.extractor.llm import (BlockedResponse, BudgetExceeded, CallBudget, GeminiClient, LLMResponse,
                                   PermanentError, QuotaExhausted, TransientError, classify)

REAL_SDK_SEND = GeminiClient._sdk_send  # autouse 차단 전 원래 구현(키 검사만 확인)
OK = LLMResponse(text="{}", model="m", input_tokens=10, output_tokens=5, finish_reason="STOP")


def err(code, status="", details=None):
    body = {"error": {"code": code, "status": status, "message": "x", "details": details or []}}
    cls = genai_errors.ServerError if code >= 500 else genai_errors.ClientError
    return cls(code, body)


DAILY = err(429, "RESOURCE_EXHAUSTED", [{"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [
    {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}])
MINUTE = err(429, "RESOURCE_EXHAUSTED", [
    {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
     "violations": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}]},
    {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "7s"}])


class Script:
    def __init__(self, *items):
        self.items = list(items)
        self.n = 0

    def __call__(self, system, user, schema):
        self.n += 1
        item = self.items.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def make(send, tmp_path=None, per_run=40, total=300, **kw):
    sleeps = []
    log = tmp_path / "llm_calls.jsonl" if tmp_path else None
    c = GeminiClient(api_key="TEST-KEY-should-not-appear", model="m", send=send, sleep=sleeps.append,
                     clock=lambda: 0.0, min_interval=0, budget=CallBudget(per_run, total, log), **kw)
    return c, sleeps


def test_classify():
    assert classify(DAILY) == ("quota_daily", None)
    assert classify(MINUTE) == ("retryable", 7.0)
    assert classify(err(503))[0] == "retryable"
    assert classify(err(500))[0] == "retryable"
    assert classify(httpx.ReadTimeout("t"))[0] == "retryable"
    assert classify(httpx.ConnectError("c"))[0] == "retryable"
    for code in (400, 401, 403, 404):
        assert classify(err(code))[0] == "permanent"
    assert classify(ValueError("x"))[0] == "permanent"


def test_success_first_try(tmp_path):
    s = Script(OK)
    c, sleeps = make(s, tmp_path)
    assert c.generate("sys", "user", dict) is OK
    assert s.n == 1 and c.budget.used_run == 1


def test_retries_503_then_succeeds_with_backoff(tmp_path):
    s = Script(err(503), httpx.ReadTimeout("t"), OK)
    c, sleeps = make(s, tmp_path)
    assert c.generate("s", "u", dict) is OK
    assert s.n == 3 and sleeps == [2.0, 4.0]


def test_rate_limit_uses_server_retry_delay(tmp_path):
    s = Script(MINUTE, OK)
    c, sleeps = make(s, tmp_path)
    c.generate("s", "u", dict)
    assert sleeps == [7.0]


def test_gives_up_after_three_retries(tmp_path):
    s = Script(err(503), err(503), err(503), err(503), OK)
    c, _ = make(s, tmp_path)
    with pytest.raises(TransientError):
        c.generate("s", "u", dict)
    assert s.n == 4  # 총 4회 시도


@pytest.mark.parametrize("code", [400, 401, 403, 404])
def test_permanent_errors_not_retried(tmp_path, code):
    s = Script(err(code), OK)
    c, _ = make(s, tmp_path)
    with pytest.raises(PermanentError):
        c.generate("s", "u", dict)
    assert s.n == 1


def test_daily_quota_stops_immediately(tmp_path):
    s = Script(DAILY, OK)
    c, _ = make(s, tmp_path)
    with pytest.raises(QuotaExhausted):
        c.generate("s", "u", dict)
    assert s.n == 1


def test_blocked_finish_reason(tmp_path):
    s = Script(LLMResponse(text=None, model="m", finish_reason="SAFETY"))
    c, _ = make(s, tmp_path)
    with pytest.raises(BlockedResponse):
        c.generate("s", "u", dict)


def test_per_run_budget_counts_retries(tmp_path):
    s = Script(err(503), err(503), OK)
    c, _ = make(s, tmp_path, per_run=2)
    with pytest.raises(BudgetExceeded):
        c.generate("s", "u", dict)
    assert s.n == 2


def test_total_budget_from_usage_log(tmp_path):
    log = tmp_path / "llm_calls.jsonl"
    log.write_text("\n".join(json.dumps({"status": "ok"}) for _ in range(5)) + "\n", encoding="utf-8")
    s = Script(OK, OK)
    c, _ = make(s, tmp_path, total=6)
    c.generate("s", "u", dict)
    with pytest.raises(BudgetExceeded, match="call_budget"):
        c.generate("s", "u", dict)
    assert s.n == 1


def test_usage_log_has_no_key_or_content(tmp_path):
    s = Script(err(503), OK)
    c, _ = make(s, tmp_path)
    c.generate("SYSTEM-SECRET-PROMPT", "USER-NOTICE-TEXT", dict)
    raw = (tmp_path / "llm_calls.jsonl").read_text(encoding="utf-8")
    lines = [json.loads(x) for x in raw.splitlines()]
    assert [x["type"] for x in lines] == ["request", "result", "request", "result"]
    results = [x for x in lines if x["type"] == "result"]
    assert [x["status"] for x in results] == ["error:ServerError(503)", "ok"]
    assert results[1]["input_tokens"] == 10
    for banned in ("TEST-KEY", "SYSTEM-SECRET", "USER-NOTICE"):
        assert banned not in raw
    assert "TEST-KEY" not in repr(c)


def test_pacing_waits_min_interval(tmp_path):
    t = [0.0]
    sleeps = []

    def sleep(x):
        sleeps.append(x)
        t[0] += x

    c = GeminiClient(api_key=None, model="m", send=Script(OK, OK), sleep=sleep, clock=lambda: t[0],
                     min_interval=4.5, budget=CallBudget(10, 10, None))
    c.generate("s", "u", dict)
    t[0] += 1.0
    c.generate("s", "u", dict)
    assert sleeps == [pytest.approx(3.5)]


def test_missing_key_rejected_before_any_network():
    c = GeminiClient(api_key=None, model="m", budget=CallBudget(5, 5, None), min_interval=0)
    with pytest.raises(PermanentError, match="GEMINI_API_KEY"):
        REAL_SDK_SEND(c, "s", "u", dict)  # 키가 없으면 SDK 클라이언트를 만들기 전에 거부


def test_settings_repr_hides_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-should-not-print")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.1-flash-lite")
    s = config.gemini_settings()
    assert s.api_key == "AIza-should-not-print" and s.model == "gemini-3.1-flash-lite"
    assert "AIza" not in repr(s) and "set" in repr(s)


def test_default_model(monkeypatch):
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    assert config.gemini_settings().model == "gemini-3.5-flash-lite"


def test_real_sdk_is_blocked_in_tests():
    c = GeminiClient(api_key="x", model="m", budget=CallBudget(5, 5, None), min_interval=0)
    with pytest.raises(AssertionError, match="실제 Gemini"):
        c._sdk_send("s", "u", dict)


def test_budget_survives_restart_and_counts_only_requests(tmp_path):
    """재시작(새 CallBudget)해도 기록 파일의 요청 수로 전체 상한을 지킨다. 결과 줄은 세지 않는다."""
    s1 = Script(err(503), OK, OK)
    c1, _ = make(s1, tmp_path, total=4)
    c1.generate("s", "u", dict)          # 요청 2회(재시도 포함)
    c1.generate("s", "u", dict)          # 요청 1회
    c2, _ = make(Script(OK, OK), tmp_path, total=4)   # 재시작
    assert c2.budget.used_before == 3
    c2.generate("s", "u", dict)
    with pytest.raises(BudgetExceeded, match="call_budget"):
        c2.generate("s", "u", dict)


def test_request_logged_before_send_even_if_process_dies(tmp_path):
    def die(system, user, schema):
        raise KeyboardInterrupt  # 실행 중단 흉내
    c, _ = make(die, tmp_path, total=10)
    with pytest.raises(KeyboardInterrupt):
        c.generate("s", "u", dict)
    assert make(Script(), tmp_path, total=10)[0].budget.used_before == 1


def test_default_budget_is_100(monkeypatch):
    monkeypatch.delenv("GEMINI_CALL_BUDGET", raising=False)
    s = config.gemini_settings()
    assert (s.call_budget, s.max_calls_per_run) == (100, 40)
