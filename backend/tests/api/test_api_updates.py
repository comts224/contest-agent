"""신규 API: 새 소식·캘린더·첨부 목록(테스트 DB, Gemini 호출 없음)."""

from __future__ import annotations

import gc
from dataclasses import replace
from datetime import date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from backend import config
from backend.api.app import create_app
from backend.changes.detect import detect_changes
from backend.db.models import Notice, NoticeMeta
from backend.db.repository import KST, upsert_notice
from backend.tests.agent.helpers import add_notice, make_agent, provider, seed_standard

pytestmark = pytest.mark.usefixtures("migrated")
API = config.ApiSettings(host="127.0.0.1", port=8200, cors_origins=("http://localhost:5273",), session_ttl=7200,
                         max_sessions=200, max_concurrent_chats=2, max_message_chars=500, agent_live=False)


@pytest.fixture
def client(db):
    seed_standard(db)
    add_notice(db, "9010", "[가상] 마감 임박 특강", "교육", start=date(2026, 12, 20), end=date(2026, 12, 30),
               end_time=time(18, 0), items=["가상대학교 재학생"])
    add_notice(db, "9011", "[가상] 시각 없는 마감 캠프", "비교과", start=date(2026, 12, 20), end=date(2026, 12, 31),
               items=["가상대학교 재학생"])
    agent, _ = make_agent(db, [])
    ast = replace(config.agent_settings(), clock_mode="demo", reference_date="2026-12-28", reference_time="12:00")
    app = create_app(api=API, agent_settings=ast, enabled_sources=["mock_site"], session_provider=provider(db),
                     agent_factory=lambda: agent)
    c = TestClient(app)
    yield c, db
    c.close()
    gc.collect()


def detect(db, when):
    detect_changes(db, ["mock_site"], run_id=None, now=when)
    db.flush()


def set_meta(db, sid, **values):
    nid = db.execute(Notice.__table__.select().where(Notice.source_id == sid)).first().id
    db.execute(update(NoticeMeta).where(NoticeMeta.notice_id == nid).values(**values))
    db.flush()
    db.expire_all()


# ── 첨부 ──────────────────────────────────────────────────────────────────

def test_attachments_list_original_links_and_parse_status(client):
    c, _ = client
    r = c.get("/api/notices/mock_site:9002/attachments")
    assert r.status_code == 200
    by = {a["filename"]: a for a in r.json()["attachments"]}
    assert by["신청서.hwpx"]["status_label"] == "분석 완료" and by["신청서.hwpx"]["notice"] is None
    assert by["지원기준.pdf"]["parse_status"] == "failed" and "원문 파일을 직접 확인" in by["지원기준.pdf"]["notice"]
    assert by["지원기준.pdf"]["original_url"].startswith("http://localhost:8100/files/9002/")
    assert "storage_path" not in by["지원기준.pdf"] and "sha256" not in by["지원기준.pdf"]
    assert c.get("/api/notices/mock_site:9999/attachments").json()["error"]["code"] == "notice_not_found"


# ── 캘린더 ────────────────────────────────────────────────────────────────

def test_calendar_json_and_ics(client):
    c, _ = client
    info = c.get("/api/notices/mock_site:9001/calendar").json()
    assert info["available"] and info["event"]["end"] == "2027-01-09T17:00:00+09:00"
    r = c.get(info["ics_url"])
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/calendar")
    assert r.headers["content-disposition"] == 'attachment; filename="mock_site-9001-deadline.ics"'
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "BEGIN:VEVENT" in r.text and "DTEND:20270109T080000Z" in r.text


def test_calendar_unavailable_returns_reason_and_409_for_ics(client):
    c, _ = client
    info = c.get("/api/notices/mock_site:9006/calendar").json()
    assert not info["available"] and info["reason_code"] == "no_deadline" and info["google_url"] is None
    r = c.get("/api/notices/mock_site:9006/calendar.ics")
    assert r.status_code == 409
    err = r.json()["error"]
    assert err["code"] == "calendar_unavailable" and err["details"] == [{"loc": "notice_id", "msg": "no_deadline"}]
    assert c.get("/api/notices/bad id!/calendar").status_code in (404, 422)


# ── 새 소식 ───────────────────────────────────────────────────────────────

def test_updates_before_baseline_shows_only_deadline_soon(client):
    c, _ = client
    j = c.get("/api/updates").json()
    assert j["detection"]["initialized"] is False and j["cursor"]["latest_change_id"] is None
    assert {it["notice_id"]: it["kinds"] for it in j["items"]} == {"mock_site:9010": ["deadline_soon"],
                                                                   "mock_site:9011": ["deadline_soon"]}
    soon = {it["notice_id"]: it for it in j["items"]}
    assert soon["mock_site:9011"]["deadline"]["time_specified"] is False
    assert soon["mock_site:9010"]["dedupe_keys"] == ["deadline_soon:mock_site:9010:2026-12-30T18:00:00+09:00"]
    assert j["counts"] == {"new": 0, "changed": 0, "deadline_soon": 2}
    assert any("제목·신청 방법" in n for n in j["notes"]) and any("기준점" in n for n in j["notes"])
    assert c.get("/api/updates?deadline_within_days=0").json()["items"] == []


def test_updates_new_changed_and_cursor(client):
    c, db = client
    t0 = datetime.now(KST) - timedelta(hours=2)
    detect(db, t0)  # 기준점
    set_meta(db, "9001", apply_end_date=date(2027, 1, 16),
             apply_end_at=datetime(2027, 1, 16, 17, 0, tzinfo=KST))
    upsert_notice(db, source="mock_site", source_id="9050", url="http://localhost:8100/notices/9050",
                  title="[가상] 새 해커톤", body_html="<p>b</p>", body_text="b", site_category="공모전",
                  now=t0 + timedelta(minutes=30))
    detect(db, t0 + timedelta(hours=1))
    j = c.get("/api/updates").json()
    by = {it["notice_id"]: it for it in j["items"]}
    assert j["detection"]["initialized"] and j["counts"]["new"] == 1 and j["counts"]["changed"] == 1
    ch = by["mock_site:9001"]
    assert ch["kinds"] == ["changed"] and ch["verified"] and ch["changes"][0]["field"] == "apply_period"
    assert ch["changes"][0]["summary"] == "신청 마감 2027-01-09 17:00 → 2027-01-16 17:00"
    assert ch["dedupe_keys"] == [f"change:{ch['changes'][0]['change_id']}"]
    assert ch["card"]["period"]["apply_end"] == "2027-01-16"  # 카드는 현재 값
    new = by["mock_site:9050"]
    assert new["kinds"] == ["new"] and new["dedupe_keys"] == ["new:mock_site:9050"]
    assert new["card"]["analysis_state"] == "missing" and new["card"]["eligibility"]["verdict"] == "unknown"
    order = [it["notice_id"] for it in j["items"]]
    assert order.index("mock_site:9010") > order.index("mock_site:9001")  # 마감 임박은 신규·변경 뒤
    cur = j["cursor"]["latest_change_id"]
    again = c.get(f"/api/updates?after={cur}").json()
    assert all(it["kinds"] == ["deadline_soon"] for it in again["items"])


def test_updates_unverified_change_marked(client):
    c, db = client
    detect(db, datetime.now(KST) - timedelta(hours=2))
    set_meta(db, "9001", apply_end_date=None, apply_end_time=None, apply_end_at=None, apply_end_time_specified=False,
             conflicts=[{"field": "apply_end", "origin": "code", "description": "다름"}])
    detect(db, datetime.now(KST) - timedelta(hours=1))
    it = {x["notice_id"]: x for x in c.get("/api/updates").json()["items"]}["mock_site:9001"]
    assert it["verified"] is False and it["changes"][0]["verified"] is False
    assert it["changes"][0]["before"]["end"] == "2027-01-09"  # 이전에 확인된 값


def test_updates_filters_and_hide_ineligible_keeps_unknown(client):
    c, db = client
    detect(db, datetime.now(KST) - timedelta(hours=2))
    for sid in ("9004", "9002"):  # 9004: 4학년·졸업생 대상(3학년 → 불가), 9002: 첨부 분석 실패(판단 불가)
        set_meta(db, sid, capacity="30명")
    detect(db, datetime.now(KST) - timedelta(hours=1))
    sid = c.post("/api/sessions").json()["session_id"]
    h = {"X-Session-Id": sid}
    c.put("/api/sessions/profile", headers=h, json={"year": 3, "enrollment": "재학", "degree": "학부",
                                                    "school_member": True})
    full = {x["notice_id"]: x["card"]["eligibility"]["verdict"] for x in c.get("/api/updates", headers=h).json()["items"]}
    assert full["mock_site:9004"] == "ineligible" and full["mock_site:9002"] == "unknown"
    j = c.get("/api/updates?hide_ineligible=true", headers=h).json()
    ids = {x["notice_id"] for x in j["items"]}
    assert "mock_site:9004" not in ids and "mock_site:9002" in ids and j["hidden_ineligible"] == 1
    only = c.get("/api/updates?categories=장학", headers=h).json()
    assert {x["notice_id"] for x in only["items"]} == {"mock_site:9002"}
    assert c.get("/api/updates?categories=없는분류").status_code == 422
    assert c.get("/api/updates?days=0").status_code == 422


def test_updates_category_filter_uses_site_category_for_unanalyzed_notice(client):
    """PR #1 리뷰 7: 아직 분석하지 않은 신규 공지도 수집한 사이트 분류로 거른다('기타'로 빠지지 않음)."""
    c, db = client
    t0 = datetime.now(KST) - timedelta(hours=2)
    detect(db, t0)
    upsert_notice(db, source="mock_site", source_id="9051", url="http://localhost:8100/notices/9051",
                  title="[가상] 분석 전 해커톤", body_html="<p>b</p>", body_text="b", site_category="공모전",
                  now=t0 + timedelta(minutes=30))
    detect(db, t0 + timedelta(hours=1))
    contest = {x["notice_id"]: x for x in c.get("/api/updates?categories=공모전").json()["items"]}
    assert contest["mock_site:9051"]["kinds"] == ["new"]
    assert contest["mock_site:9051"]["card"]["category"] == "공모전"
    others = {x["notice_id"] for x in c.get("/api/updates?categories=기타").json()["items"]}
    assert "mock_site:9051" not in others
