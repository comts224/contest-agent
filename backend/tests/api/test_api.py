"""서비스 API 테스트: 테스트 DB + 가짜 LLM(실제 Gemini 호출 없음)."""

from __future__ import annotations

import gc
import logging
import threading
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from backend import config
from backend.api.app import create_app
from backend.api.sessions import SessionStore
from backend.llm.client import BudgetExceeded, QuotaExhausted
from backend.tests.agent.helpers import call, make_agent, provider, resp, seed_standard

pytestmark = pytest.mark.usefixtures("migrated")

API = config.ApiSettings(host="127.0.0.1", port=8200, cors_origins=("http://localhost:5273", "http://127.0.0.1:5273"),
                         session_ttl=7200, max_sessions=200, max_concurrent_chats=2, max_message_chars=500,
                         agent_live=True)
FINAL = call("final_answer", "f", message="AI 공모전 1건을 찾았습니다.",
             recommendations=[{"notice_id": "mock_site:9001", "reason": "AI 주제 공모전"}], follow_up_questions=[])


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def make(db):
    seed_standard(db)
    clients = []

    def _make(script=(), *, api=API, store=None, factory=None, raise_errors=True):
        agent, fake = make_agent(db, list(script))
        ast = replace(config.agent_settings(), clock_mode="demo", reference_date="2026-12-28", reference_time="12:00")
        app = create_app(api=api, agent_settings=ast, enabled_sources=["mock_site"], session_provider=provider(db),
                         agent_factory=factory or (lambda: agent), store=store)
        client = TestClient(app, raise_server_exceptions=raise_errors)
        clients.append(client)
        return client, fake
    yield _make
    # 테스트 클라이언트의 이벤트 루프 소켓을 여기서 정리한다(남겨 두면 다른 테스트 도중 GC 경고가 섞인다)
    for client in clients:
        client.close()
    gc.collect()


def new_session(c) -> str:
    r = c.post("/api/sessions")
    assert r.status_code == 201
    return r.json()["session_id"]


def H(sid):
    return {"X-Session-Id": sid}


# ── 상태·메타 ─────────────────────────────────────────────────────────────

def test_health_reports_state_without_secrets(make):
    c, _ = make()
    r = c.get("/api/health")
    body = r.json()
    assert r.status_code == 200 and body["status"] == "ok" and body["db"] == "ok"
    assert body["reference"]["demo_mode"] is True and body["reference"]["reference_time"] == "2026-12-28 12:00"
    assert body["agent"]["live"] is True and isinstance(body["agent"]["api_key_configured"], bool)
    assert set(body["agent"]["call_budget"]) == {"used_total", "total"}
    key = config.agent_settings().api_key
    if key:
        assert key not in r.text


def test_meta_lists_options(make):
    c, _ = make()
    m = c.get("/api/meta").json()
    assert "공모전" in m["categories"] and {"code": "open", "label": "모집 중"} in m["statuses"]
    assert {"name": "school_member", "label": "본교 소속 여부"} in m["profile_fields"]
    assert m["limits"] == {"message_max_chars": 500, "list_max_limit": 50, "recommendations_max": 10}


def test_openapi_docs_available(make):
    c, _ = make()
    assert c.get("/api/docs").status_code == 200 and "/api/chat" in c.get("/api/openapi.json").json()["paths"]


# ── 세션·사용자 조건 격리 ───────────────────────────────────────────────────

def test_session_ids_are_random_and_profiles_isolated(make):
    c, _ = make()
    a, b = new_session(c), new_session(c)
    assert a != b and len(a) == 43
    r = c.put("/api/sessions/profile", headers=H(a), json={"department": "컴퓨터공학과", "year": 3})
    assert r.status_code == 200 and r.json()["provided_fields"] == ["department", "year"]
    assert c.get("/api/sessions/profile", headers=H(a)).json()["profile"] == {"department": "컴퓨터공학과", "year": 3}
    other = c.get("/api/sessions/profile", headers=H(b)).json()
    assert other == {"profile": {}, "provided_fields": []}  # 다른 세션의 조건은 보이지 않는다
    assert a not in c.get("/api/sessions/profile", headers=H(b)).text


def test_profile_put_replaces_and_empty_clears(make):
    c, _ = make()
    s = new_session(c)
    c.put("/api/sessions/profile", headers=H(s), json={"year": 3, "enrollment": "재학"})
    c.put("/api/sessions/profile", headers=H(s), json={})
    assert c.get("/api/sessions/profile", headers=H(s)).json()["provided_fields"] == []


@pytest.mark.parametrize("headers,status,code", [
    ({}, 400, "session_required"),
    ({"X-Session-Id": "x" * 43}, 404, "session_not_found"),
    ({"X-Session-Id": "../../etc"}, 404, "session_not_found"),
])
def test_session_header_errors(make, headers, status, code):
    c, _ = make()
    r = c.get("/api/sessions/profile", headers=headers)
    assert r.status_code == status and r.json()["error"]["code"] == code


def test_delete_session_removes_profile(make):
    c, _ = make()
    s = new_session(c)
    c.put("/api/sessions/profile", headers=H(s), json={"year": 2})
    assert c.delete("/api/sessions", headers=H(s)).status_code == 204
    assert c.get("/api/sessions/profile", headers=H(s)).status_code == 404
    assert c.delete("/api/sessions").json()["error"]["code"] == "session_required"


def test_session_expires_after_ttl(make):
    clk = Clock()
    c, _ = make(store=SessionStore(ttl=7200, max_sessions=200, clock=clk))
    s = new_session(c)
    clk.t += 7000
    assert c.get("/api/sessions/profile", headers=H(s)).status_code == 200  # 사용하면 연장
    clk.t += 7201
    assert c.get("/api/sessions/profile", headers=H(s)).json()["error"]["code"] == "session_not_found"


def test_session_limit_rejects_without_evicting_others(make):
    clk = Clock()
    c, _ = make(store=SessionStore(ttl=7200, max_sessions=2, clock=clk))
    a, _b = new_session(c), new_session(c)
    r = c.post("/api/sessions")
    assert r.status_code == 503 and r.json()["error"]["code"] == "session_limit"
    assert c.get("/api/sessions/profile", headers=H(a)).status_code == 200  # 기존 세션은 유지
    clk.t += 7201
    assert c.post("/api/sessions").status_code == 201  # 만료분 정리 후 생성


# ── 질문(Agent) ───────────────────────────────────────────────────────────

def test_chat_disabled_unless_agent_live(make):
    c, fake = make([resp(FINAL)], api=replace(API, agent_live=False))
    s = new_session(c)
    r = c.post("/api/chat", headers=H(s), json={"message": "AI 공모전 찾아줘"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "agent_live_disabled"
    assert fake.requests == []  # LLM을 부르지 않음


def test_chat_returns_cards_trace_and_coverage(make):
    c, fake = make([resp(call("search_notices", "c1", keywords="AI 공모전")), resp(FINAL)])
    s = new_session(c)
    r = c.post("/api/chat", headers=H(s), json={"message": "AI 공모전 찾아줘"})
    body = r.json()
    assert r.status_code == 200 and body["status"] == "ok" and body["api_version"] == "api-v1"
    assert [x["notice_id"] for x in body["cards"]] == ["mock_site:9001"]
    assert body["coverage"] == {"total_matched": 1, "shown": 1, "complete": True}
    assert [t.get("name") or t["type"] for t in body["trace"]] == ["llm", "search_notices", "llm", "final"]
    assert body["reference"]["demo_mode"] is True and body["cards"][0]["mock_label"]
    assert s not in r.text  # 응답에 세션 ID를 싣지 않는다


def test_chat_profile_form_stays_in_own_session_and_not_in_trace(make):
    c, _ = make([resp(call("check_eligibility", "c1", notice_id="mock_site:9001")), resp(FINAL)])
    a, b = new_session(c), new_session(c)
    r = c.post("/api/chat", headers=H(a), json={"message": "AI 공모전 지원돼?", "profile_form": {
        "department": "컴퓨터공학과", "year": 3, "enrollment": "재학", "degree": "학부", "school_member": True}})
    body = r.json()
    assert body["profile_fields"] == ["department", "year", "enrollment", "degree", "school_member"]
    assert body["cards"][0]["eligibility"]["verdict"] == "eligible"
    assert "컴퓨터공학과" not in str(body["trace"])
    assert c.get("/api/sessions/profile", headers=H(a)).json()["profile"]["department"] == "컴퓨터공학과"
    assert c.get("/api/sessions/profile", headers=H(b)).json()["profile"] == {}


@pytest.mark.parametrize("payload,code", [
    ({"message": "가" * 501}, "message_too_long"),
    ({"message": ""}, "invalid_request"),
    ({"message": "hi", "sql": "DROP"}, "invalid_request"),
    ({"message": "hi", "profile_form": {"gpa": 9.9}}, "invalid_request"),
])
def test_chat_input_validation(make, payload, code):
    c, fake = make()
    s = new_session(c)
    r = c.post("/api/chat", headers=H(s), json=payload)
    assert r.status_code == 422 and r.json()["error"]["code"] == code and fake.requests == []
    assert "9.9" not in r.text  # 오류 응답에 입력값을 되돌려 주지 않는다


def test_chat_requires_valid_session(make):
    c, fake = make()
    r = c.post("/api/chat", json={"message": "hi"})
    assert r.json()["error"]["code"] == "session_required"
    r = c.post("/api/chat", headers=H("a" * 43), json={"message": "hi"})
    assert r.json()["error"]["code"] == "session_not_found" and fake.requests == []


def _blocking_script(started: threading.Event, release: threading.Event):
    def first(history, allowed):
        started.set()
        release.wait(5)
        return resp(FINAL)
    return [first]


def test_same_session_concurrent_chat_is_rejected(make):
    started, release = threading.Event(), threading.Event()
    c, _ = make(_blocking_script(started, release))
    s = new_session(c)
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", c.post("/api/chat", headers=H(s), json={"message": "a"})))
    t.start()
    assert started.wait(5)
    r2 = c.post("/api/chat", headers=H(s), json={"message": "b"})
    r3 = c.put("/api/sessions/profile", headers=H(s), json={"year": 1})
    release.set()
    t.join(5)
    assert r2.status_code == 409 and r2.json()["error"]["code"] == "session_busy"
    assert r3.status_code == 409 and out["r"].status_code == 200


def test_global_concurrency_limit(make):
    started, release = threading.Event(), threading.Event()
    c, _ = make(_blocking_script(started, release), api=replace(API, max_concurrent_chats=1))
    a, b = new_session(c), new_session(c)
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", c.post("/api/chat", headers=H(a), json={"message": "a"})))
    t.start()
    assert started.wait(5)
    r2 = c.post("/api/chat", headers=H(b), json={"message": "b"})
    release.set()
    t.join(5)
    assert r2.status_code == 429 and r2.json()["error"]["code"] == "too_many_requests"
    assert out["r"].status_code == 200


@pytest.mark.parametrize("exc,code", [(QuotaExhausted("daily"), "quota_exhausted"),
                                      (BudgetExceeded("budget"), "call_budget_exceeded")])
def test_quota_and_budget_map_to_503(make, exc, code):
    c, _ = make([exc])
    s = new_session(c)
    r = c.post("/api/chat", headers=H(s), json={"message": "hi"})
    assert r.status_code == 503 and r.json()["error"]["code"] == code


def test_unexpected_error_is_generic(make):
    def boom():
        raise RuntimeError("내부 경로 C:/secret 노출 금지")
    c, _ = make(factory=boom, raise_errors=False)
    s = new_session(c)
    r = c.post("/api/chat", headers=H(s), json={"message": "hi"})
    assert r.status_code == 500 and r.json() == {"error": {"code": "internal_error", "message": "서버 내부 오류가 발생했습니다."}}


def test_logs_have_no_session_id_message_or_profile_values(make, caplog):
    c, _ = make([resp(FINAL)])
    with caplog.at_level(logging.INFO):
        s = new_session(c)
        c.put("/api/sessions/profile", headers=H(s), json={"department": "기계공학과", "year": 4})
        c.post("/api/chat", headers=H(s), json={"message": "비밀질문내용 AI 공모전"})
        c.get("/api/notices", headers=H(s))
        c.delete("/api/sessions", headers=H(s))
    text = caplog.text
    assert "POST /api/chat 200" in text
    for leak in (s, "비밀질문내용", "기계공학과"):
        assert leak not in text


# ── 공지 목록·상세(Gemini 없음) ─────────────────────────────────────────────

def test_notice_list_default_and_filters(make):
    c, fake = make()
    r = c.get("/api/notices").json()
    ids = [x["notice_id"] for x in r["results"]]
    assert "mock_site:9003" not in ids and "eligibility_note" in r and r["mock_data"] is True
    r = c.get("/api/notices", params={"categories": ["공모전"], "status": ["open", "closed"]}).json()
    assert {x["notice_id"] for x in r["results"]} == {"mock_site:9001", "mock_site:9003"}
    r = c.get("/api/notices", params={"open_from": "2027-01-01", "open_to": "2027-01-31"}).json()
    assert "mock_site:9005" in [x["notice_id"] for x in r["results"]]
    r = c.get("/api/notices", params={"status": ["open", "upcoming", "closed", "rolling", "unknown_period"],
                                      "limit": 50}).json()
    assert r["returned"] == r["total_matched"] == 7  # 화면 목록은 10건 넘게 볼 수 있다
    assert fake.requests == []


@pytest.mark.parametrize("params", [{"limit": 51}, {"categories": ["게임"]},
                                    {"open_from": "2027-02-01", "open_to": "2027-01-01"}, {"deadline_from": "어제"}])
def test_notice_list_validation(make, params):
    c, _ = make()
    r = c.get("/api/notices", params=params)
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_request"


def test_notice_list_and_detail_use_session_profile(make):
    c, _ = make()
    s = new_session(c)
    c.put("/api/sessions/profile", headers=H(s), json={"year": 3, "enrollment": "재학", "degree": "학부",
                                                       "school_member": True})
    rows = {x["notice_id"]: x for x in c.get("/api/notices", headers=H(s)).json()["results"]}
    assert rows["mock_site:9001"]["eligibility"] == "eligible"
    assert "eligibility" not in c.get("/api/notices").json()["results"][0]
    card = c.get("/api/notices/mock_site:9001", headers=H(s)).json()["card"]
    assert card["eligibility"]["verdict"] == "eligible" and card["url"].endswith("/notices/9001")
    anon = c.get("/api/notices/mock_site:9001").json()["card"]
    assert anon["eligibility"]["verdict"] == "unknown"


def test_notice_detail_errors_and_damaged_attachment(make):
    c, _ = make()
    assert c.get("/api/notices/mock_site:0000").json()["error"]["code"] == "notice_not_found"
    assert c.get("/api/notices/a;b").status_code == 422
    card = c.get("/api/notices/9002").json()["card"]
    assert card["required_documents"]["status"] == "partial" and card["eligibility"]["verdict"] == "unknown"
    assert c.get("/api/notices/mock_site:9001", headers=H("b" * 43)).json()["error"]["code"] == "session_not_found"


# ── CORS ──────────────────────────────────────────────────────────────────

def test_cors_allows_only_react_dev_origin(make):
    c, _ = make()
    ok = c.options("/api/chat", headers={"Origin": "http://localhost:5273", "Access-Control-Request-Method": "POST",
                                         "Access-Control-Request-Headers": "content-type,x-session-id"})
    assert ok.status_code == 200 and ok.headers["access-control-allow-origin"] == "http://localhost:5273"
    assert "x-session-id" in ok.headers["access-control-allow-headers"].lower()
    bad = c.get("/api/meta", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in bad.headers


def test_framework_errors_use_same_error_format(make):
    c, _ = make()
    s = new_session(c)
    r = c.post("/api/chat", headers={**H(s), "Content-Type": "application/json"}, content="AI 공모전".encode("cp949"))
    assert r.status_code in (400, 422) and r.json()["error"]["code"] in ("invalid_json", "invalid_request")
    r = c.get("/api/nothing")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    r = c.patch("/api/sessions")
    assert r.status_code == 405 and r.json()["error"]["code"] == "method_not_allowed"
