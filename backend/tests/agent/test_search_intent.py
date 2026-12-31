"""검색 의도 구분 회귀(팀원 PR 재검토 지적): 본인 자격·관심 분야·일반 낱말은 검색을 좁히지 않고,
'대상·만·필요' 같은 필수 검색 조건은 그대로 둔다. 학과 이름 정확 일치는 학과 조건만 충족시킨다."""

from datetime import date

import pytest

from backend.agent.controller import AgentSession
from backend.agent.eligibility import evaluate
from backend.agent.intent import classify_terms
from backend.agent.profile import UserProfile
from backend.agent.tools import ToolContext, run_tool, split_terms
from backend.tests.agent.helpers import CLOCK, add_notice, call, make_agent, resp

S = ("가상대학교", "본교")


@pytest.mark.parametrize("kw,turns,required,relaxed", [
    ("저소득층 장학금", ["저소득층 대상 장학금 알려줘"], ["저소득층", "장학금"], []),
    ("저소득층 장학금", ["저는 저소득층인데 장학금 알려줘"], ["장학금"], [("저소득층", "self")]),
    # 본인 자격과 필수 조건이 같은 발화에 있으면 필수 유지
    ("저소득층 장학금", ["저는 저소득층인데 저소득층 대상 장학금만 알려줘"], ["저소득층", "장학금"], []),
    ("컴퓨터공학과 공모전", ["컴퓨터공학과 대상 공모전 알려줘"], ["컴퓨터공학과", "공모전"], []),
    ("컴퓨터공학과 공모전", ["저는 컴퓨터공학과인데 공모전 알려줘"], ["공모전"], [("컴퓨터공학과", "self")]),
    ("3학년 프로그램", ["3학년 대상 프로그램 알려줘"], ["3학년"], [("프로그램", "generic")]),
    ("토익 800점", ["토익 800점 이상이 필요한 프로그램 알려줘"], ["토익", "800점"], []),
    ("토익 800점 취업", ["저는 토익 800점인데 취업 프로그램 알려줘"], ["취업"], [("토익", "self"), ("800점", "self")]),
    # 후속 정정: 가장 최근 발화를 따른다
    ("저소득층 장학금", ["저는 저소득층인데 장학금 알려줘", "아 저소득층 대상인 것만 보여줘"], ["저소득층", "장학금"], []),
    ("저소득층 장학금", ["저소득층 대상 장학금 알려줘", "아니 저는 저소득층인데 다른 장학금도 다 보여줘"], ["장학금"], [("저소득층", "self")]),
    ("AI 공모전", ["저는 AI에 관심 있는데 공모전 알려줘"], ["공모전"], [("ai", "interest")]),
    # 근거가 없으면 지금처럼 필수(보수적): 표현 없음·다른 사람·부정·가정, 발화에 없는 낱말
    ("저소득층 장학금", ["저소득층 장학금 알려줘"], ["저소득층", "장학금"], []),
    ("저소득층 장학금", ["제 동생이 저소득층인데 장학금 알려줘"], ["저소득층", "장학금"], []),
    ("저소득층 장학금", ["저는 저소득층은 아닌데 장학금 알려줘"], ["저소득층", "장학금"], []),
    ("저소득층 장학금", ["저소득층이면 받을 수 있는 장학금 알려줘"], ["저소득층", "장학금"], []),
    ("인공지능 공모전", ["AI 공모전 알려줘"], ["인공지능", "공모전"], []),
    # 일반 낱말이라도 사용자가 명시해 요청하면 유지
    ("프로그램", ["'프로그램'이라는 말이 들어간 공지 알려줘"], ["프로그램"], []),
    ("취업 프로그램", ["취업 프로그램만 보여줘"], ["취업", "프로그램"], []),
])
def test_classify_terms(kw, turns, required, relaxed):
    r = classify_terms(split_terms(kw), turns)
    assert r.required == required and [(x["term"], x["as"]) for x in r.relaxed] == relaxed


def _ctx(db, texts, **profile):
    return ToolContext(session=db, enabled_sources=["mock_site"], clock=CLOCK, school_names=S,
                       profile=UserProfile(**profile), user_texts=texts, interpret_terms=True)


def _seed(db):
    add_notice(db, "7001", "[가상] 성적우수 장학금", "장학", items=["가상대학교 재학생", "직전 학기 평점 3.5 이상"],
               body="지원 자격: 가상대학교 재학생, 직전 학기 평점 3.5 이상")
    add_notice(db, "7002", "[가상] 저소득층 학생 생활비 장학금", "장학", items=["기초생활수급자 또는 차상위계층 가상대학교 재학생"],
               body="저소득층 학생 생활비 장학금. 지원 자격: 기초생활수급자 또는 차상위계층 가상대학교 재학생")
    add_notice(db, "7004", "[가상] 근로장학생 모집", "장학", items=["가상대학교 재학생"], body="지원 자격: 가상대학교 재학생")
    add_notice(db, "7009", "[가상] 해외 인턴십 모집", "취업", items=["TOEIC 800점 이상인 가상대학교 재학생"],
               body="지원 자격: TOEIC 800점 이상인 가상대학교 재학생")


def _ids(r):
    return sorted(x["notice_id"].split(":")[1] for x in r["results"])


@pytest.mark.usefixtures("migrated")
def test_self_qualification_does_not_narrow_search_and_only_needing_notice_is_unknown(db):
    _seed(db)
    ctx = _ctx(db, ["저는 저소득층인데 장학금 알려줘"], school_member=True, enrollment="재학", gpa=4.0)
    r, _ = run_tool(ctx, "search_notices", {"keywords": "저소득층 장학금"})
    assert _ids(r) == ["7001", "7002", "7004"] and r["relaxed_terms"] == [{"term": "저소득층", "as": "self"}]
    v = {x["notice_id"].split(":")[1]: x["eligibility"] for x in r["results"]}
    # 소득 조건이 있는 공지만 판단 보류, 일반 공지는 그대로 판정
    assert v == {"7001": "eligible", "7002": "unknown", "7004": "eligible"}
    assert ctx.relaxed_self_terms == ["저소득층"]


@pytest.mark.usefixtures("migrated")
def test_required_condition_kept_even_with_self_statement(db):
    _seed(db)
    r, _ = run_tool(_ctx(db, ["저는 저소득층인데 저소득층 대상 장학금만 알려줘"]), "search_notices", {"keywords": "저소득층 장학금"})
    assert _ids(r) == ["7002"] and "relaxed_terms" not in r


@pytest.mark.usefixtures("migrated")
def test_toeic_synonym_and_profile_terms_not_in_note(db):
    _seed(db)
    r, _ = run_tool(_ctx(db, ["토익 800점 이상이 필요한 프로그램 알려줘"]), "search_notices", {"keywords": "토익 800점"})
    assert _ids(r) == ["7009"]  # 원문은 TOEIC
    ctx = _ctx(db, ["저는 토익 800점인데 인턴 찾아줘"])
    run_tool(ctx, "search_notices", {"keywords": "토익 800점 인턴"})
    assert ctx.relaxed_self_terms == []  # 어학 점수는 사용자 조건 칸으로 판정하므로 따로 안내하지 않음


@pytest.mark.usefixtures("migrated")
def test_agent_appends_code_note_and_trace_keeps_counts_only(db):
    _seed(db)
    script = [resp(call("search_notices", "s", keywords="저소득층 장학금")),
              resp(call("final_answer", "f", message="장학금을 찾았어요.", recommendations=[], follow_up_questions=[]))]
    agent, _ = make_agent(db, script)
    out = agent.run(AgentSession(profile=UserProfile()), "저는 저소득층인데 장학금 알려줘")
    assert "'저소득층'" in out.message and "좁히지 않았습니다" in out.message
    summary = next(t["summary"] for t in out.trace if t.get("type") == "tool")
    assert summary["relaxed_terms"] == {"self": 1} and "저소득층" not in str(summary)


@pytest.mark.parametrize("items,profile,expected", [
    (["컴퓨터공학과 재학생"], {"enrollment": "재학", "department": "컴퓨터공학과"}, "eligible"),
    # 학과 일치는 학과 조건만 충족: 다른 필수 자격은 따로 판정
    (["컴퓨터공학과 재학생", "직전 학기 평점 3.5 이상"], {"enrollment": "재학", "department": "컴퓨터공학과"}, "unknown"),
    (["컴퓨터공학과 4학년 재학생"], {"enrollment": "재학", "department": "컴퓨터공학과", "year": 3}, "ineligible"),
    (["컴퓨터공학과 재학생"], {"enrollment": "휴학", "department": "컴퓨터공학과"}, "ineligible"),
    (["컴퓨터공학과 및 소프트웨어공학과 재학생"], {"enrollment": "재학", "department": "소프트웨어공학과"}, "eligible"),
    (["경영학과 재학생"], {"enrollment": "재학", "department": "컴퓨터공학과"}, "unknown"),  # 복수전공 등 확인 필요
    (["컴퓨터공학과 재학생"], {"enrollment": "재학"}, "unknown"),  # 학과를 모름
    (["가상대학교 재학생", "컴퓨터공학과 학생은 제외"], {"school_member": True, "enrollment": "재학", "department": "컴퓨터공학과"}, "unknown"),
])
def test_department_exact_match_only_satisfies_department(items, profile, expected):
    r = evaluate([{"text": t, "source": "body"} for t in items], UserProfile(**profile), ref=date(2026, 12, 28), school_names=S)
    assert r.verdict == expected


@pytest.mark.usefixtures("migrated")
def test_list_api_path_keeps_every_typed_word_required(db):
    # 목록 API(/api/notices)는 사용자가 입력창에 직접 쓴 낱말이므로 다시 해석하지 않는다(API 동작 유지)
    _seed(db)
    add_notice(db, "7010", "[가상] 취업 역량 프로그램", "취업", body="취업 준비 프로그램")
    ctx = ToolContext(session=db, enabled_sources=["mock_site"], clock=CLOCK, school_names=S,
                      profile=UserProfile(interests=["인턴"]), user_texts=[])
    r, _ = run_tool(ctx, "search_notices", {"keywords": "취업 프로그램"})
    assert _ids(r) == ["7010"] and "relaxed_terms" not in r
    r, _ = run_tool(ctx, "search_notices", {"keywords": "저소득층 장학금"})
    assert _ids(r) == ["7002"]
