"""12/31 독립 검증 회귀: 답변 문장의 신청 기간 날짜와 카드 대조, 검색 낱말의 띄어쓰기·합성어·뜻이 다른 낱말."""

import pytest

from backend.agent.answer import ground_dates
from backend.agent.controller import AgentSession
from backend.agent.profile import UserProfile
from backend.agent.tools import ToolContext, run_tool, split_terms
from backend.tests.agent.helpers import CLOCK, add_notice, call, make_agent, resp

from datetime import date

CARD = {"title": "[가상] 데이터 분석 공모전", "analysis_state": "fresh",
        "period": {"apply_start": "2026-12-01", "apply_end": "2027-01-09"}}
OTHER = {"title": "[가상] 데이터 시각화 공모전", "analysis_state": "fresh",
         "period": {"apply_start": "2026-12-01", "apply_end": "2027-01-20"}}


@pytest.mark.parametrize("sentence,kept", [
    ("데이터 분석 공모전은 1월 20일에 마감돼요.", False),
    ("데이터 분석 공모전은 1월 9일에 마감돼요.", True),
    ("데이터 분석 공모전 신청은 12월 1일부터예요.", True),
    ("데이터 시각화 공모전은 1월 20일까지 신청할 수 있어요.", True),
    ("데이터 분석 공모전은 1/20 마감이에요.", False),
    ("데이터 분석 공모전은 평점 3.5 이상이면 신청할 수 있어요.", True),  # 평점은 날짜가 아님
    ("데이터 분석 공모전 결과는 2월 3일 발표예요.", True),  # 신청 기간을 말하지 않음
    ("두 공모전 모두 1월 20일 마감이에요.", True),  # 어느 카드인지 특정할 수 없으면 숫자 검사에 맡김
])
def test_ground_dates_by_card(sentence, kept):
    text, removed = ground_dates(sentence, [CARD, OTHER])
    assert (text == sentence) is kept and bool(removed) is not kept


def test_ground_dates_card_reason_uses_own_card():
    text, removed = ground_dates("1월 20일까지 신청할 수 있어 여유가 있어요.", [CARD, OTHER], own=CARD)
    assert text == "" and "다른 날짜" in removed[0]["why"]


def test_ground_dates_unanalyzed_card_has_no_period_to_confirm():
    stale = {**CARD, "analysis_state": "stale"}
    text, removed = ground_dates("데이터 분석 공모전은 1월 9일에 마감돼요.", [stale])
    assert text == "" and "확인되지 않은" in removed[0]["why"]


@pytest.mark.usefixtures("migrated")
def test_answer_date_must_match_mentioned_card(db):
    add_notice(db, "8101", "[가상] 데이터 분석 공모전", end=date(2027, 1, 9))
    add_notice(db, "8102", "[가상] 데이터 시각화 공모전", end=date(2027, 1, 20))
    fin = resp(call("final_answer", "f", message="데이터 분석 공모전은 1월 20일에 마감돼요. 시각화 공모전도 있어요.",
                    recommendations=[{"notice_id": "mock_site:8101", "reason": "1월 20일까지 접수해요."},
                                     {"notice_id": "mock_site:8102", "reason": "1월 20일까지 접수해요."}],
                    follow_up_questions=[]))
    agent, _ = make_agent(db, [resp(call("search_notices", "s", keywords="데이터 공모전")), fin])
    out = agent.run(AgentSession(profile=UserProfile()), "데이터 공모전 찾아줘")
    assert "1월 20일" not in out.message and "시각화 공모전도 있어요" in out.message
    assert out.cards[0]["reason"] is None and out.cards[1]["reason"] == "1월 20일까지 접수해요."


@pytest.mark.parametrize("kw,expected", [
    ("AI공모전", ["ai", "공모전"]),
    ("인공지능공모전", ["인공지능", "공모전"]),
    ("데이터분석", ["데이터분석"]),
    ("공모전", ["공모전"]),
    ("sw 교육", ["sw", "교육"]),
])
def test_split_terms(kw, expected):
    assert split_terms(kw) == expected


@pytest.mark.usefixtures("migrated")
def test_search_spacing_compound_and_false_friends(db):
    for sid, title, cat in [("8401", "[가상] AI 해커톤 공모전", "공모전"), ("8402", "[가상] 데이터 분석 공모전", "공모전"),
                            ("8403", "[가상] 코딩 테스트 대비 특강", "교육"), ("8404", "[가상] 공모주 투자 특강", "교육"),
                            ("8405", "[가상] 장학사 특강", "교육"), ("8406", "[가상] 창업 아이디어 공모", "공모전"),
                            ("8407", "[가상] 성적우수 장학금", "장학")]:
        add_notice(db, sid, title, cat)
    ctx = ToolContext(session=db, enabled_sources=["mock_site"], clock=CLOCK, school_names=("가상대학교",),
                      profile=UserProfile(), user_texts=[])

    def found(kw):
        r, _ = run_tool(ctx, "search_notices", {"keywords": kw})
        return {x["notice_id"].split(":")[1] for x in r["results"]}
    assert "8401" in found("AI공모전")
    assert "8402" in found("데이터분석")
    assert "8403" in found("코딩테스트")
    assert "8404" not in found("공모전") and "8406" in found("공모전")
    assert "8405" not in found("장학") and "8407" in found("장학")
    assert "8404" in found("공모주")  # 사용자가 그 낱말을 직접 말하면 찾는다
