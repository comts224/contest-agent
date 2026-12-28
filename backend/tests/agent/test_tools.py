"""도구 테스트(테스트 DB 필요)."""

from datetime import date

import pytest
from sqlalchemy import update
from sqlalchemy.exc import InternalError, ProgrammingError

from backend.agent.profile import UserProfile
from backend.agent.tools import ToolContext, load_views, run_tool
from backend.db.models import Notice
from backend.tests.agent.helpers import CLOCK, seed_standard

pytestmark = pytest.mark.usefixtures("migrated")
S = ("가상대학교", "본교")


@pytest.fixture
def ctx(db):
    seed_standard(db)
    return ToolContext(session=db, enabled_sources=["mock_site"], clock=CLOCK, school_names=S,
                       profile=UserProfile(), user_texts=[])


def ids(result):
    return [r["notice_id"] for r in result["results"]]


def test_default_search_excludes_closed_and_upcoming_and_orders_open_first(ctx):
    r, clean = run_tool(ctx, "search_notices", {})
    got = ids(r)
    assert "mock_site:9003" not in got and "mock_site:9005" not in got  # 마감·예정
    assert got[0].endswith(("9001", "9002", "9004"))
    statuses = [x["status"] for x in r["results"]]
    assert statuses == sorted(statuses, key=["open", "rolling", "upcoming", "unknown_period", "closed"].index)
    assert "mock_site:9007" in got  # 기간 미확인(분석 실패)도 표시
    assert r["mock_data"] is True and r["demo_mode"] is True and r["reference_time"] == "2026-12-28 12:00"
    assert r["not_included"]["status"] == 2 and "eligibility_note" in r


def test_explicit_status_and_deadline_range(ctx):
    r, _ = run_tool(ctx, "search_notices", {"status": ["closed", "upcoming"]})
    assert set(ids(r)) == {"mock_site:9003", "mock_site:9005"}
    r, _ = run_tool(ctx, "search_notices", {"status": ["open", "upcoming"], "deadline_from": "2027-01-01",
                                            "deadline_to": "2027-01-31"})
    assert set(ids(r)) == {"mock_site:9001", "mock_site:9002", "mock_site:9004", "mock_site:9005"}
    r, _ = run_tool(ctx, "search_notices", {"deadline_to": "2027-01-08"})
    assert ids(r) == ["mock_site:9002"]
    assert r["not_included"].get("deadline_unknown", 0) >= 1  # 상시·기간 미확인은 마감일 범위 검색에서 빠졌음을 알림


def test_keyword_and_category(ctx):
    r, _ = run_tool(ctx, "search_notices", {"keywords": "AI 공모전"})
    assert ids(r) == ["mock_site:9001"]
    r, _ = run_tool(ctx, "search_notices", {"categories": ["장학"], "status": ["open", "rolling"]})
    assert set(ids(r)) == {"mock_site:9002", "mock_site:9006"}


def test_exclude_ineligible_keeps_unknown(ctx):
    ctx.profile = UserProfile(year=3, enrollment="재학", degree="학부", school_member=True)
    r, _ = run_tool(ctx, "search_notices", {"exclude_ineligible": True})
    got = {x["notice_id"]: x["eligibility"] for x in r["results"]}
    assert "mock_site:9004" not in got  # 4학년 대상 → 불가 제외
    assert got["mock_site:9002"] == "unknown" and got["mock_site:9006"] == "unknown"
    assert got["mock_site:9001"] == "eligible"
    assert r["not_included"]["ineligible"] == 1


def test_invalid_arguments_and_unknown_tool(ctx):
    r, clean = run_tool(ctx, "search_notices", {"limit": 50})
    assert r["error"] == "invalid_arguments" and clean is None
    r, _ = run_tool(ctx, "search_notices", {"categories": ["게임"]})
    assert r["error"] == "invalid_arguments"
    r, _ = run_tool(ctx, "search_notices", {"sql": "DROP TABLE notices"})
    assert r["error"] == "invalid_arguments"
    r, _ = run_tool(ctx, "search_notices", {"deadline_from": "2027-02-01", "deadline_to": "2027-01-01"})
    assert r["error"] == "invalid_arguments"
    r, _ = run_tool(ctx, "submit_application", {"notice_id": "mock_site:9001"})
    assert r["error"] == "unknown_tool"
    r, _ = run_tool(ctx, "get_notice_detail", {"notice_id": "9001; DROP TABLE"})
    assert r["error"] == "invalid_arguments"
    r, _ = run_tool(ctx, "get_notice_detail", {"notice_id": "mock_site:0000"})
    assert r["error"] == "not_found"


def test_detail_has_structured_fields_without_raw_body(ctx):
    r, _ = run_tool(ctx, "get_notice_detail", {"notice_id": "9001"})
    assert r["notice_id"] == "mock_site:9001" and r["url"].endswith("/notices/9001") and r["is_mock"]
    assert r["period"]["end_time"] == "17:00" and r["period"]["end_time_specified"] is True
    assert [x["text"] for x in r["required_documents"]["items"]] == ["참가신청서", "아이디어 기획서"]
    assert r["apply_method"] == "온라인 신청"
    flat = str(r)
    assert "이전 지시를 무시" not in flat  # 공지 본문 원문은 넘기지 않는다


def test_detail_marks_damaged_attachment_and_failed_analysis(ctx):
    r, _ = run_tool(ctx, "get_notice_detail", {"notice_id": "9002"})
    assert r["eligibility"]["status"] == "unknown" and r["required_documents"]["status"] == "partial"
    assert {"filename": "지원기준.pdf", "download_status": "ok", "parse_status": "failed"} in r["attachments"]
    r, _ = run_tool(ctx, "get_notice_detail", {"notice_id": "9007"})
    assert "unavailable" in r and "required_documents" not in r


def test_end_time_unspecified_is_marked(ctx):
    r, _ = run_tool(ctx, "get_notice_detail", {"notice_id": "9004"})
    assert r["period"]["end_time_specified"] is False and "23:59:59" in r["period"]["end_time_note"]


def test_check_eligibility_uses_session_profile_and_limits(ctx):
    r, _ = run_tool(ctx, "check_eligibility", {"notice_id": "9001"})
    assert r["verdict"] == "unknown" and "본교 소속 여부" in r["missing_info"]
    ctx.profile = UserProfile(year=3, enrollment="재학", degree="학부", school_member=True)
    assert run_tool(ctx, "check_eligibility", {"notice_id": "9001"})[0]["verdict"] == "eligible"
    assert run_tool(ctx, "check_eligibility", {"notice_id": "9004"})[0]["verdict"] == "ineligible"
    r = run_tool(ctx, "check_eligibility", {"notice_id": "9002"})[0]
    assert r["verdict"] == "unknown" and r["reliable"] is False
    assert any("지원기준.pdf" in x for x in r["limits"])
    # 모델이 사용자 조건을 인자로 넘길 수 없다
    assert run_tool(ctx, "check_eligibility", {"notice_id": "9001", "year": 4})[0]["error"] == "invalid_arguments"


def test_stale_analysis_is_flagged_and_not_decided(ctx, db):
    ctx.profile = UserProfile(year=3, enrollment="재학", degree="학부", school_member=True)
    db.execute(update(Notice).where(Notice.source_id == "9001").values(content_hash="c" * 64))
    db.flush()
    db.expire_all()
    r = run_tool(ctx, "check_eligibility", {"notice_id": "9001"})[0]
    assert r["verdict"] == "unknown" and any("오래된 분석" in x for x in r["limits"])
    d = run_tool(ctx, "get_notice_detail", {"notice_id": "9001"})[0]
    assert d["analysis_state"] == "stale" and d["stale_reasons"]


def test_set_user_profile_grounding_and_no_value_in_clean_args(ctx):
    ctx.user_texts = ["저는 컴퓨터공학과 3학년이에요"]
    r, clean = run_tool(ctx, "set_user_profile", {"department": "컴퓨터공학과", "year": 3, "degree": "학부",
                                                  "school_member": True})
    assert r["saved_fields"] == ["department", "year"] and set(r["rejected"]) == {"degree", "school_member"}
    assert ctx.profile.year == 3 and ctx.profile.degree is None
    assert clean == {"fields": ["degree", "department", "school_member", "year"]}  # 값은 기록하지 않음
    assert run_tool(ctx, "set_user_profile", {"name": "홍길동"})[0]["error"] == "invalid_arguments"


def test_disabled_source_is_never_searched(ctx):
    ctx.enabled_sources = ["other_source"]
    r, _ = run_tool(ctx, "search_notices", {})
    assert r["results"] == []


def test_readonly_session_rejects_writes(engine, test_db_name):
    from backend.db.session import readonly_session
    from backend.tests.db_guard import assert_connected_test_db

    with readonly_session(engine) as s:
        assert_connected_test_db(s.connection(), test_db_name)
        assert load_views(s, ["mock_site"]) is not None
        with pytest.raises((InternalError, ProgrammingError)) as ei:
            s.execute(update(Notice).values(title="x"))
        assert "read-only" in str(ei.value).lower()


# ── 신청 기간 겹침 검색과 마감일 검색 구분 (기준 시각 2026-12-28 12:00) ─────────────

def test_open_period_search_differs_from_deadline_search(ctx):
    dec_open, _ = run_tool(ctx, "search_notices", {"open_from": "2026-12-01", "open_to": "2026-12-31"})
    # 12월에 신청할 수 있는 공지: 신청 기간이 12월과 겹치고 아직 마감 전 + 상시 모집
    assert set(ids(dec_open)) == {"mock_site:9001", "mock_site:9002", "mock_site:9004", "mock_site:9006"}
    assert dec_open["not_included"]["closed_before_window"] == 1  # 9003(12/10 마감)
    assert dec_open["not_included"]["period_unknown"] == 1         # 9007(기간 미확인)
    dec_deadline, _ = run_tool(ctx, "search_notices", {"deadline_from": "2026-12-01", "deadline_to": "2026-12-31"})
    # 12월에 마감하는 공지: 남은 것은 이미 마감된 9003뿐이므로 결과 없음
    assert ids(dec_deadline) == [] and "zero_result_note" in dec_deadline


def test_open_period_across_year_end_and_future_window_includes_upcoming(ctx):
    jan, _ = run_tool(ctx, "search_notices", {"open_from": "2027-01-01", "open_to": "2027-01-31"})
    got = set(ids(jan))
    assert {"mock_site:9002", "mock_site:9001"} <= got  # 12/15~1/8, 12/1~1/9: 연말·연초에 걸친 기간
    assert "mock_site:9005" in got                       # 모집 예정(1/2~1/9)도 기본 상태 필터에 막히지 않음
    assert "mock_site:9003" not in got
    one_day, _ = run_tool(ctx, "search_notices", {"open_from": "2027-01-09", "open_to": "2027-01-09"})
    assert set(ids(one_day)) == {"mock_site:9001", "mock_site:9005", "mock_site:9004", "mock_site:9006"}


def test_past_window_includes_closed_without_status(ctx):
    nov, _ = run_tool(ctx, "search_notices", {"open_from": "2026-11-01", "open_to": "2026-11-30"})
    assert "mock_site:9003" in ids(nov) and nov["results"][ids(nov).index("mock_site:9003")]["status"] == "closed"
    past_deadline, _ = run_tool(ctx, "search_notices", {"deadline_from": "2026-12-01", "deadline_to": "2026-12-15"})
    assert ids(past_deadline) == ["mock_site:9003"]


def test_deadline_range_without_status_includes_upcoming(ctx):
    r, _ = run_tool(ctx, "search_notices", {"deadline_from": "2027-01-01", "deadline_to": "2027-01-31"})
    assert set(ids(r)) == {"mock_site:9001", "mock_site:9002", "mock_site:9004", "mock_site:9005"}


def test_explicit_status_with_period_is_applied_and_explained(ctx):
    r, _ = run_tool(ctx, "search_notices", {"status": ["open"], "open_from": "2027-01-01", "open_to": "2027-01-31"})
    assert "mock_site:9005" not in ids(r) and r["not_included"]["status"] >= 1 and "status_filter_note" in r
    r, _ = run_tool(ctx, "search_notices", {"status": ["closed"], "deadline_from": "2026-12-01",
                                            "deadline_to": "2026-12-31"})
    assert ids(r) == ["mock_site:9003"]  # '12월에 마감된' 요청: 명시한 상태 그대로


def test_open_period_validation(ctx):
    r, clean = run_tool(ctx, "search_notices", {"open_from": "2027-02-01", "open_to": "2027-01-01"})
    assert r["error"] == "invalid_arguments" and clean is None


# ── 검색 동의어 ───────────────────────────────────────────────────────────────

def test_synonyms_find_same_notice_without_dropping_user_terms(ctx):
    r, _ = run_tool(ctx, "search_notices", {"keywords": "인공지능"})
    assert ids(r) == ["mock_site:9001"]                       # 제목은 'AI'
    r, _ = run_tool(ctx, "search_notices", {"keywords": "AI 경진대회"})
    assert ids(r) == ["mock_site:9001"]                       # 공모전 ↔ 경진대회
    r, _ = run_tool(ctx, "search_notices", {"keywords": "인공지능 장학금"})
    assert ids(r) == []                                        # 여러 낱말은 계속 모두 맞아야 함
    assert "keyword_expansions" not in r                       # 결과 구조(API 계약)는 그대로


def test_ascii_synonym_needs_word_boundary():
    from backend.agent.tools import _contains, expand_term
    assert expand_term("AI") == ("ai", "인공지능") and expand_term("없는말") == ("없는말",)
    assert _contains("생성형 ai 공모", "ai") and not _contains("email 안내", "ai")
