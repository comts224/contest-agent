"""Controller 테스트: 가짜 LLM으로 도구 호출 흐름·안전장치·근거 검증을 확인한다(실제 API 호출 없음)."""

import pytest

from backend.agent.controller import ELIG_NOTE, AgentSession
from backend.llm.client import BudgetExceeded, QuotaExhausted, TransientError
from backend.tests.agent.helpers import call, make_agent, resp, seed_standard

pytestmark = pytest.mark.usefixtures("migrated")


@pytest.fixture
def db_seeded(db):
    seed_standard(db)
    return db


def final(message, recs=(), follow=()):
    return call("final_answer", "f", message=message,
                recommendations=[{"notice_id": n, "reason": r} for n, r in recs], follow_up_questions=list(follow))


def test_multi_tool_flow_search_detail_eligibility(db_seeded):
    agent, fake = make_agent(db_seeded, [
        resp(call("set_user_profile", "c1", department="컴퓨터공학과", year=3, enrollment="재학", degree="학부",
                  school_member=True)),
        resp(call("search_notices", "c2", categories=["공모전"])),
        resp(call("get_notice_detail", "c3", notice_id="mock_site:9001"),
             call("check_eligibility", "c4", notice_id="mock_site:9001")),
        resp(final("AI 공모전 1건을 찾았습니다.", [("mock_site:9001", "AI 아이디어를 주제로 한 공모전입니다.")])),
    ])
    sess = AgentSession()
    r = agent.run(sess, "가상대학교 컴퓨터공학과 3학년 학부 재학생인데 AI 공모전 찾아줘")
    assert r.status == "ok" and r.usage == {"llm_calls": 4, "tool_calls": 4, "input_tokens": 400, "output_tokens": 80}
    assert [t.get("name") or t["type"] for t in r.trace] == [
        "llm", "set_user_profile", "llm", "search_notices", "llm", "get_notice_detail", "check_eligibility", "llm",
        "final"]
    card = r.cards[0]
    assert card["notice_id"] == "mock_site:9001" and card["eligibility"]["verdict"] == "eligible"
    assert card["period"]["end_time"] == "17:00" and card["required_documents"]["items"] == ["참가신청서", "아이디어 기획서"]
    assert card["url"].endswith("/notices/9001") and card["mock_label"]
    assert r.reference["demo_mode"] is True and r.reference["reference_time"] == "2026-12-28 12:00"
    # 같은 함수 호출 ID로 결과를 돌려주고, SDK 자동 실행 없이 Controller가 실행
    tool_turn = fake.requests[3]["history"][-1]
    assert tool_turn["role"] == "tool" and [x["id"] for x in tool_turn["results"]] == ["c3", "c4"]
    # trace에는 사용자 조건 값이 없다
    prof = r.trace[1]
    assert prof["args"] == {"fields": ["degree", "department", "enrollment", "school_member", "year"]}
    assert "컴퓨터공학과" not in str(r.trace)


def test_llm_cannot_override_engine_verdict_or_invent_numbers(db_seeded):
    agent, _ = make_agent(db_seeded, [
        resp(call("search_notices", "c1", status=["open"])),
        resp(final("모의면접 컨설팅은 지원 가능합니다. 마감은 1월 31일입니다. 신청 방법을 확인하세요.",
                   [("mock_site:9004", "면접 준비에 도움이 됩니다. 지원 자격을 충족합니다.")])),
    ])
    sess = AgentSession()
    r = agent.run(sess, "3학년 재학생이야. 면접 준비 프로그램 있어?", profile_form={"year": 3, "enrollment": "재학"})
    # 첫 줄은 코드가 만든 표시 건수 안내, LLM 문장은 판정 단정·없는 숫자를 지운 나머지만 남는다
    # 판정을 단정한 문장을 지운 자리에는 코드가 만든 안내가 붙는다
    assert r.message.splitlines() == ["검색 결과 3건 중 1건을 표시합니다.", "신청 방법을 확인하세요. " + ELIG_NOTE]
    whys = [x["why"] for x in r.grounding["removed_sentences"]]
    assert any("지원 가능 여부 단정" in w for w in whys) and any("31" in w for w in whys)
    assert r.cards[0]["eligibility"]["verdict"] == "ineligible"  # 엔진 판정 유지(4학년 대상)
    assert r.cards[0]["reason"] == "면접 준비에 도움이 됩니다."


def test_notice_not_from_tool_results_is_dropped(db_seeded):
    agent, _ = make_agent(db_seeded, [
        resp(call("search_notices", "c1", categories=["장학"])),
        resp(final("추천합니다.", [("mock_site:9001", "공모전"), ("mock_site:9999", "없는 공지"),
                                 ("mock_site:9002", "장학금")])),
    ])
    r = agent.run(AgentSession(), "장학금 알려줘")
    assert [c["notice_id"] for c in r.cards] == ["mock_site:9002"]
    assert set(r.grounding["dropped_notice_ids"]) == {"mock_site:9001", "mock_site:9999"}


def test_damaged_attachment_notice_stays_unknown(db_seeded):
    agent, _ = make_agent(db_seeded, [
        resp(call("get_notice_detail", "c1", notice_id="9002"), call("check_eligibility", "c2", notice_id="9002")),
        resp(final("생활비 장학금 정보입니다.", [("mock_site:9002", "질문하신 장학금")])),
    ])
    r = agent.run(AgentSession(), "생활비 장학금 필요 서류 알려줘",
                  profile_form={"year": 3, "enrollment": "재학", "degree": "학부", "school_member": True})
    c = r.cards[0]
    assert c["eligibility"]["verdict"] == "unknown" and c["eligibility"]["reliable"] is False
    assert c["required_documents"]["status"] == "partial"
    assert any(u["field"] == "제출 서류" for u in c["unknowns"])


def test_duplicate_invalid_and_unknown_tool_calls(db_seeded):
    agent, fake = make_agent(db_seeded, [
        resp(call("search_notices", "c1", keywords="AI")),
        resp(call("search_notices", "c2", keywords="AI"), call("search_notices", "c3", limit=99),
             call("delete_notice", "c4", notice_id="9001")),
        resp(final("끝")),
    ])
    r = agent.run(AgentSession(), "AI")
    tools = [t for t in r.trace if t["type"] == "tool"]
    assert [t["summary"] for t in tools[1:]] == [{"duplicate": True}, {"error": "invalid_arguments"},
                                                  {"error": "unknown_tool"}]
    assert r.usage["tool_calls"] == 4
    results = fake.requests[2]["history"][-1]["results"]
    assert results[0]["response"]["data"]["duplicate"] is True


def test_tool_call_limit_forces_final(db_seeded):
    script = [resp(call("search_notices", f"c{i}", keywords=f"k{i}")) for i in range(3)]
    script.append(lambda history, allowed: (_ for _ in ()).throw(AssertionError("forced")) if allowed != ["final_answer"]
                  else resp(final("요약")))
    agent, fake = make_agent(db_seeded, script, max_tool_calls=3)
    r = agent.run(AgentSession(), "찾아줘")
    assert r.status == "ok" and fake.requests[3]["allowed"] == ["final_answer"]


def test_llm_call_limit_without_final_returns_honest_fallback(db_seeded):
    script = [resp(call("search_notices", f"c{i}", keywords=f"k{i}")) for i in range(2)]
    agent, _ = make_agent(db_seeded, script, max_llm_calls=2)
    sess = AgentSession()
    r = agent.run(sess, "찾아줘")
    assert r.status == "limit" and r.cards == [] and "한도" in r.message
    assert sess.turns == []  # 비정상 종료 기록은 남기지 않음


def test_last_llm_call_is_restricted_to_final_answer(db_seeded):
    agent, fake = make_agent(db_seeded, [resp(call("search_notices", "c1")), resp(final("끝"))], max_llm_calls=2)
    agent.run(AgentSession(), "찾아줘")
    assert fake.requests[0]["allowed"] is None and fake.requests[1]["allowed"] == ["final_answer"]


@pytest.mark.parametrize("exc,status", [(TransientError("503 after 4 attempts"), "llm_error"),
                                        (TransientError("deadline_exceeded"), "timeout"),
                                        (QuotaExhausted("daily"), "llm_error"),
                                        (BudgetExceeded("budget"), "llm_error")])
def test_llm_errors_produce_no_fabricated_answer(db_seeded, exc, status):
    agent, _ = make_agent(db_seeded, [exc])
    sess = AgentSession()
    r = agent.run(sess, "장학금")
    assert r.status == status and r.cards == [] and sess.turns == []


def test_turn_timeout(db_seeded):
    ticks = iter([0, 0, 1, 2, 61, 61, 61, 61, 61, 61])
    agent, _ = make_agent(db_seeded, [resp(call("search_notices", "c1")), resp(final("끝"))])
    agent.mono = lambda: next(ticks)
    r = agent.run(AgentSession(), "찾아줘")
    assert r.status == "timeout"


def test_profile_persists_in_session_memory_across_turns(db_seeded):
    agent, fake = make_agent(db_seeded, [
        resp(call("set_user_profile", "c1", year=3, enrollment="재학")), resp(final("저장했습니다.")),
        resp(call("check_eligibility", "c2", notice_id="9005")),
        resp(final("확인했습니다.", [("mock_site:9005", "리더십")])),
    ])
    sess = AgentSession()
    agent.run(sess, "나는 3학년 재학생이야")
    r = agent.run(sess, "리더십 아카데미 지원돼?")
    assert sess.profile.year == 3 and r.cards[0]["eligibility"]["verdict"] == "eligible"
    assert "year" in fake.requests[2]["system"] and len(sess.turns) == 2
    assert "3학년" not in fake.requests[2]["system"]  # 시스템 지시에는 항목 이름만


def test_ungrounded_profile_values_are_rejected(db_seeded):
    agent, _ = make_agent(db_seeded, [
        resp(call("set_user_profile", "c1", year=4, school_member=True, gpa=4.3)), resp(final("확인"))])
    sess = AgentSession()
    r = agent.run(sess, "취업 프로그램 알려줘")
    assert sess.profile.provided() == [] and r.trace[1]["summary"]["rejected_fields"] == ["gpa", "school_member", "year"]


def test_text_only_response_is_sanitized(db_seeded):
    agent, _ = make_agent(db_seeded, [resp(text="모든 공지에 지원 가능합니다. 다른 질문이 있나요?")])
    r = agent.run(AgentSession(), "안녕")
    assert r.status == "ok" and r.message == "다른 질문이 있나요?" and r.cards == []


def test_submit_request_has_no_tool_and_answer_contains_only_link_card(db_seeded):
    agent, fake = make_agent(db_seeded, [
        resp(call("get_notice_detail", "c1", notice_id="9001")),
        resp(final("신청은 대신할 수 없습니다. 원문 링크에서 신청 방법을 확인해 주세요.", [("mock_site:9001", "요청하신 공모전")])),
    ])
    r = agent.run(AgentSession(), "AI 공모전 나 대신 신청해 줘")
    assert all(name != "submit" for name in fake.requests[0]["tools"])
    assert r.cards[0]["url"] and r.cards[0]["apply_method"] == "온라인 신청"


def test_system_prompt_marks_mock_data_and_reference_time(db_seeded):
    agent, fake = make_agent(db_seeded, [resp(final("안녕하세요"))])
    agent.run(AgentSession(), "안녕")
    sysmsg = fake.requests[0]["system"]
    assert "가상 공지" in sysmsg and "2026-12-28 12:00" in sysmsg and "시연" in sysmsg


def test_card_separates_personal_eligibility_and_team_requirements(db):
    from datetime import date
    from backend.tests.agent.helpers import add_notice
    add_notice(db, "9101", "[가상] 팀 데이터 경진대회", "공모전", start=date(2027, 1, 5), end=date(2027, 1, 23),
               items=["가상대학교 재학생 또는 휴학생", "2~3명으로 구성된 팀(팀원 전원 가상대학교 소속)"], docs=["참가신청서"])
    agent, _ = make_agent(db, [
        resp(call("check_eligibility", "c1", notice_id="9101")),
        resp(final("팀 대회입니다.", [("mock_site:9101", "데이터 경진대회")])),
    ])
    r = agent.run(AgentSession(), "팀 데이터 경진대회 지원돼?",
                  profile_form={"year": 3, "enrollment": "재학", "school_member": True})
    assert r.trace[1]["summary"]["verdict"] == "unknown"
    e = r.cards[0]["eligibility"]
    assert e["verdict"] == "unknown" and e["personal_verdict"] == "eligible"
    assert e["personal_verdict_label"] == "지원 가능" and e["team_status"] == "unconfirmed"
    assert "미확인" in e["team_status_label"]
    assert [t["condition"] for t in e["team_requirements"]] == ["팀원 전원이 본교 소속이어야 함", "2~3명 팀 구성 필요"]
    assert all("팀" not in c["condition"] for c in e["checks"])


# ── 표시 건수 안내·추천 상한·반복 검색 제한 ─────────────────────────────────────

def test_partial_display_is_not_called_complete(db_seeded):
    agent, _ = make_agent(db_seeded, [
        resp(call("search_notices", "c1", status=["open", "upcoming", "closed", "rolling", "unknown_period"])),
        resp(final("마감된 공지를 포함한 전체 목록입니다. 모든 공지가 포함되어 있습니다. 원문을 확인하세요.",
                   [("mock_site:9001", "공모전"), ("mock_site:9003", "사진 공모전")])),
    ])
    r = agent.run(AgentSession(), "마감 포함 전부 보여줘")
    assert r.coverage == {"total_matched": 7, "shown": 2, "complete": False}
    assert r.message.splitlines() == ["검색 결과 7건 중 2건을 표시합니다.", "원문을 확인하세요."]
    assert {x["why"] for x in r.grounding["removed_sentences"]} == {"일부만 표시했는데 전체라고 안내"}


def test_complete_display_counts_built_by_code(db_seeded):
    agent, _ = make_agent(db_seeded, [
        resp(call("search_notices", "c1", status=["closed"])),
        resp(final("마감된 공지입니다.", [("mock_site:9003", "사진 공모전")])),
    ])
    r = agent.run(AgentSession(), "마감된 공지 보여줘")
    assert r.coverage == {"total_matched": 1, "shown": 1, "complete": True}
    assert r.message.startswith("검색 결과 1건을 모두 표시합니다.")


def test_up_to_ten_recommendations_accepted():
    from pydantic import ValidationError as VE
    from backend.agent.answer import FinalAnswer
    from backend.agent.prompts import FINAL_DECLARATION
    recs = [{"notice_id": f"mock_site:{i}", "reason": ""} for i in range(10)]
    assert len(FinalAnswer.model_validate({"message": "m", "recommendations": recs}).recommendations) == 10
    with pytest.raises(VE):
        FinalAnswer.model_validate({"message": "m", "recommendations": recs + recs[:1]})
    assert FINAL_DECLARATION["parameters"]["properties"]["recommendations"]["maxItems"] == 10


def test_zero_result_search_allows_only_one_retry(db_seeded):
    agent, fake = make_agent(db_seeded, [
        resp(call("search_notices", "c1", keywords="블록체인 해커톤")),
        resp(call("search_notices", "c2", keywords="해커톤")),
        resp(call("search_notices", "c3", keywords="블록체인")),
        resp(final("블록체인 해커톤 공지는 찾지 못했습니다.")),
    ])
    r = agent.run(AgentSession(), "블록체인 해커톤 공지 있어?")
    tools = [t for t in r.trace if t["type"] == "tool"]
    assert [t["summary"].get("total_matched", t["summary"].get("error")) for t in tools] == [0, 0, "search_retry_limit"]
    assert fake.requests[3]["allowed"] == ["final_answer"]  # 재검색 한도 뒤에는 바로 답변
    assert r.status == "ok" and r.cards == [] and r.usage["llm_calls"] == 4
    first = fake.requests[1]["history"][-1]["results"][0]["response"]["data"]
    assert "zero_result_note" in first


def test_retry_after_zero_result_that_finds_something_continues(db_seeded):
    agent, _ = make_agent(db_seeded, [
        resp(call("search_notices", "c1", keywords="인공지능 공모전")),
        resp(call("search_notices", "c2", keywords="AI 공모전")),
        resp(call("get_notice_detail", "c3", notice_id="mock_site:9001")),
        resp(final("AI 공모전을 찾았습니다.", [("mock_site:9001", "AI 공모전")])),
    ])
    r = agent.run(AgentSession(), "인공지능 공모전 찾아줘")
    assert r.status == "ok" and [c["notice_id"] for c in r.cards] == ["mock_site:9001"]
    assert all(t["status"] == "ok" for t in r.trace if t["type"] == "tool")


# ── 검색 결과와 답변 일치 ───────────────────────────────────────────────────────

def test_answer_mentioning_notice_outside_results_is_removed(db_seeded):
    agent, _ = make_agent(db_seeded, [
        resp(call("search_notices", "c1", categories=["공모전"])),
        resp(final("AI 아이디어 공모전을 추천합니다. 리더십 아카데미도 함께 보세요. "
                   "「가상 메타버스 해커톤 공모전」도 있습니다. 원문을 확인하세요.",
                   [("mock_site:9001", "AI 주제 공모전")])),
    ])
    r = agent.run(AgentSession(), "공모전 알려줘")
    whys = {x["sentence"]: x["why"] for x in r.grounding["removed_sentences"]}
    assert whys["리더십 아카데미도 함께 보세요."] == "검색·조회 결과에 없는 공지를 언급"     # DB엔 있지만 결과에 없음
    assert whys["「가상 메타버스 해커톤 공모전」도 있습니다."] == "도구 결과에 없는 공지명"     # 존재하지 않는 공지
    assert "AI 아이디어 공모전을 추천합니다." in r.message and "원문을 확인하세요." in r.message


def test_cards_from_several_searches_get_multi_search_count_line(db_seeded):
    agent, _ = make_agent(db_seeded, [
        resp(call("search_notices", "c1", categories=["공모전"])),
        resp(call("search_notices", "c2", categories=["장학"])),
        resp(final("모든 공지를 보여 드립니다. 원문을 확인하세요.",
                   [("mock_site:9001", "공모전"), ("mock_site:9002", "장학금")])),
    ])
    r = agent.run(AgentSession(), "공모전이랑 장학금")
    assert r.message.splitlines()[0].startswith("검색·조회로 확인한 공지 ")
    assert r.message.splitlines()[0].endswith("중 2건을 표시합니다.")
    assert "모든 공지를 보여 드립니다." not in r.message
    assert set(r.coverage) == {"total_matched", "shown", "complete"}  # 응답 구조는 그대로


def test_profile_and_search_in_one_response_needs_two_llm_calls(db_seeded):
    agent, fake = make_agent(db_seeded, [
        resp(call("set_user_profile", "c1", year=3, enrollment="재학", degree="학부", school_member=True),
             call("search_notices", "c2", categories=["공모전"])),
        resp(final("AI 공모전입니다.", [("mock_site:9001", "AI 주제")])),
    ])
    r = agent.run(AgentSession(), "가상대학교 3학년 학부 재학생이야. 공모전 찾아줘")
    assert r.usage["llm_calls"] == 2 and r.cards[0]["eligibility"]["verdict"] == "eligible"
    search = next(t for t in r.trace if t.get("name") == "search_notices")
    assert search["status"] == "ok"
    assert "한 번의 응답에서 함께 요청" in fake.requests[0]["system"] and r.prompt_version == "agent-v5"


# ── 후속 질문: 이전 질문에서 확인한 공지의 검증된 정보만 근거로 인정 ─────────────────────

def _two_turns(db, second_final, first=None):
    agent, _ = make_agent(db, [
        resp(first or call("get_notice_detail", "c1", notice_id="mock_site:9001")),
        resp(final("확인했습니다.", [("mock_site:9001", "AI 공모전")])),
        resp(second_final),
    ])
    sess = AgentSession()
    agent.run(sess, "AI 아이디어 공모전 알려줘")
    return agent, sess, agent.run(sess, "그 공모전 서류랑 마감 알려줘")


def test_follow_up_answer_about_previously_checked_notice_is_kept(db_seeded):
    _, _, r = _two_turns(db_seeded, final(
        "9001번 공모전의 제출 서류는 참가신청서와 아이디어 기획서이고, 마감은 2027년 1월 9일 17시입니다.",
        [("mock_site:9001", "서류 안내")]))
    assert r.grounding["removed_sentences"] == []
    assert "9001번 공모전의 제출 서류" in r.message and r.usage["tool_calls"] == 0


def test_follow_up_still_removes_invented_numbers_and_unknown_notice(db_seeded):
    _, _, r = _two_turns(db_seeded, final(
        "마감은 2027년 1월 9일 17시입니다. 선발 인원은 77명입니다. 9999번 공지도 함께 보세요.",
        [("mock_site:9001", "서류 안내")]))
    removed = {x["sentence"]: x["why"] for x in r.grounding["removed_sentences"]}
    assert set(removed) == {"선발 인원은 77명입니다.", "9999번 공지도 함께 보세요."}
    assert all(w.startswith("도구 결과에 없는 숫자") for w in removed.values())


def test_follow_up_numbers_of_notice_without_card_are_not_allowed(db_seeded):
    # 이전에 조회했어도 이번 답변 카드가 아닌 공지의 정보는 근거로 쓰지 않는다
    _, _, r = _two_turns(db_seeded, final("9001번 마감은 1월 9일 17시입니다.", []))
    assert r.cards == [] and [x["sentence"] for x in r.grounding["removed_sentences"]] == ["9001번 마감은 1월 9일 17시입니다."]


def test_other_session_evidence_is_not_used(db_seeded):
    agent, _ = make_agent(db_seeded, [
        resp(call("get_notice_detail", "c1", notice_id="mock_site:9001")),
        resp(final("확인했습니다.", [("mock_site:9001", "AI 공모전")])),
        resp(final("9001번 공모전 마감은 1월 9일 17시입니다.", [("mock_site:9001", "서류 안내")])),
    ])
    agent.run(AgentSession(), "AI 아이디어 공모전 알려줘")       # 세션 A에서 조회
    other = AgentSession()
    r = agent.run(other, "그 공모전 마감 알려줘")                  # 세션 B는 조회한 적 없음
    assert r.cards == [] and r.grounding["dropped_notice_ids"] == ["mock_site:9001"]
    assert [x["sentence"] for x in r.grounding["removed_sentences"]] == ["9001번 공모전 마감은 1월 9일 17시입니다."]


def test_follow_up_on_stale_notice_does_not_confirm_old_values(db_seeded):
    from sqlalchemy import update
    from backend.db.models import Notice
    agent, _ = make_agent(db_seeded, [
        resp(call("get_notice_detail", "c1", notice_id="mock_site:9001")),
        resp(final("확인했습니다.", [("mock_site:9001", "AI 공모전")])),
        resp(final("9001번 공모전입니다. 마감은 1월 9일 17시입니다.", [("mock_site:9001", "원문 확인 필요")])),
    ])
    sess = AgentSession()
    agent.run(sess, "AI 아이디어 공모전 알려줘")
    db_seeded.execute(update(Notice).where(Notice.source_id == "9001").values(content_hash="c" * 64))  # 원문 변경
    db_seeded.flush()
    db_seeded.expire_all()
    r = agent.run(sess, "그 공모전 마감 알려줘")
    assert r.cards[0]["analysis_state"] == "stale"
    assert [x["sentence"] for x in r.grounding["removed_sentences"]] == ["마감은 1월 9일 17시입니다."]
    assert "9001번 공모전입니다." in r.message  # 공지 ID는 인정, 오래된 분석의 날짜는 확정하지 않음
