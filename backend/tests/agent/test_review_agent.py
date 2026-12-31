"""PR #1 리뷰 회귀: 답변 문장과 지원 판정 카드 불일치(5), 조건 변경 후 이전 판정 재사용(6),
미분석 공지의 사이트 분류(7)."""

import pytest

from backend.agent.answer import sanitize
from backend.agent.controller import ELIG_NOTE, AgentSession
from backend.agent.profile import UserProfile
from backend.agent.tools import ToolContext, run_tool
from backend.db.repository import upsert_notice
from backend.tests.agent.helpers import CLOCK, NOW, call, make_agent, resp, seed_standard

must_remove = ["이 공모전은 지원 가능합니다.", "3학년이시니 충분히 신청하실 수 있어요.", "참가 가능합니다.", "응모하실 수 있습니다.",
    "조건에 해당되시네요.", "요건을 모두 만족하십니다.", "지원 대상이에요.", "참여하셔도 됩니다.", "대학원생 대상이라 신청이 어렵습니다.",
    "아쉽지만 해당되지 않습니다.", "자격이 충분해 보여요.", "지원 가능 여부는 카드에서 확인하세요. 다만 지원 가능합니다.",
    "지원 가능 여부와 관계없이 지원 가능해요!", "신청 자격을 갖추셨어요.", "충족하지 못합니다.", "자격 요건에 부합합니다.",
    "지원이 불가합니다.", "신청할 수 없어요.", "지원 대상이 아닙니다.", "대상에 해당합니다.", "학생분은 대상이세요."]
must_keep = ["지원 가능 여부는 카드에서 확인하세요.", "마감일은 1월 9일입니다.", "지원 자격과 제출 서류는 카드에 정리했어요.",
    "신청 방법은 온라인 접수입니다.", "신청 기간은 12월 31일까지입니다.", "참가 신청은 홈페이지에서 하실 수 있어요.",
    "학과를 알려주시면 지원할 수 있는지 확인해 드릴게요.", "지원 가능 여부를 확인하려면 학년을 알려주세요.",
    "홈페이지에서 신청하실 수 있어요.", "이메일로 접수할 수 있습니다.", "AI 관련 공모전 3건을 찾았어요.",
    "모집 중인 장학금은 1건입니다.", "판단 불가 항목은 주관 부서에 확인해 보세요.", "제출 서류는 신청서와 재학증명서예요.",
    "신청하실 수 있는지 궁금하시면 학년을 알려 주세요?", "팀 구성 요건은 신청 전에 확인이 필요해요."]
DIGITS = set("0123456789") | {"12", "31", "9"}


@pytest.mark.parametrize("sentence", must_remove)
def test_verdict_claims_removed(sentence):
    assert sanitize(sentence, DIGITS)[1], sentence


@pytest.mark.parametrize("sentence", must_keep)
def test_non_claims_kept(sentence):
    kept, removed = sanitize(sentence, DIGITS)
    assert not removed and kept == sentence


# ── DB 사용(가짜 LLM) ──────────────────────────────────────────────────────────

@pytest.mark.usefixtures("migrated")
def test_answer_cannot_contradict_card(db):
    seed_standard(db)  # 9004: 4학년·졸업생 대상
    script = [resp(call("check_eligibility", "a", notice_id="mock_site:9004")),
              resp(call("final_answer", "b", message="3학년이시니 충분히 신청하실 수 있어요. 지원 대상이에요.",
                        recommendations=[{"notice_id": "mock_site:9004", "reason": "참가 가능합니다."}],
                        follow_up_questions=[]))]
    agent, _ = make_agent(db, script)
    sess = AgentSession(profile=UserProfile(year=3, enrollment="재학", degree="학부", school_member=True))
    out = agent.run(sess, "9004 저 지원돼요?")
    assert out.cards[0]["eligibility"]["verdict"] == "ineligible"
    assert out.message == ELIG_NOTE
    assert out.cards[0]["reason"] is None


@pytest.mark.usefixtures("migrated")
def test_profile_change_reruns_eligibility_in_same_turn(db):
    seed_standard(db)
    script = [resp(call("check_eligibility", "a", notice_id="mock_site:9004")),
              resp(call("set_user_profile", "b", year=3, enrollment="재학")),
              resp(call("check_eligibility", "c", notice_id="mock_site:9004")),
              resp(call("final_answer", "d", message="확인했습니다.", recommendations=[], follow_up_questions=[]))]
    agent, fake = make_agent(db, script)
    sess = AgentSession()
    agent.run(sess, "저는 3학년 재학생이에요. 9004 지원돼요?")
    results = [r for t in sess.turns[-1] if t["role"] == "tool" for r in t["results"]]
    first, saved, second = (r["response"]["data"] for r in results[:3])
    assert first["verdict"] == "unknown"
    assert "profile_changed" in saved
    assert "duplicate" not in second and second["verdict"] == "ineligible"


@pytest.mark.usefixtures("migrated")
def test_history_marks_old_verdicts_stale_after_profile_change(db):
    seed_standard(db)
    script = [resp(call("check_eligibility", "a", notice_id="mock_site:9004")),
              resp(call("final_answer", "b", message="확인했습니다.", recommendations=[], follow_up_questions=[])),
              resp(call("final_answer", "c", message="네.", recommendations=[], follow_up_questions=[]))]
    agent, fake = make_agent(db, script)
    sess = AgentSession(profile=UserProfile(year=4, enrollment="재학"))
    agent.run(sess, "저 4학년 재학생인데 9004 돼요?")
    sess.profile = UserProfile(year=3, enrollment="재학")  # 화면에서 조건을 바꿈(PUT /api/sessions/profile)
    agent.run(sess, "그럼 다른 공모전은요?")
    sent = fake.requests[-1]["history"]
    elig = [r["response"]["data"] for h in sent if h["role"] == "tool" for r in h["results"]
            if r["name"] == "check_eligibility"]
    assert elig[0].get("stale_profile") is True and "verdict" not in elig[0]
    # 세션의 원래 기록은 바꾸지 않는다
    orig = [r for t in sess.turns[0] if t["role"] == "tool" for r in t["results"] if r["name"] == "check_eligibility"]
    assert orig[0]["response"]["data"]["verdict"] == "eligible"  # 4학년일 때의 판정(3학년으로 바꾼 뒤에는 무효)


@pytest.mark.usefixtures("migrated")
def test_unanalyzed_notice_uses_site_category(db):
    seed_standard(db)
    upsert_notice(db, source="mock_site", source_id="9099", url="http://localhost:8100/notices/9099",
                  title="[가상] 새 AI 해커톤", body_html="<p>AI 해커톤</p>", body_text="AI 해커톤", site_category="공모전", now=NOW)
    upsert_notice(db, source="mock_site", source_id="9098", url="http://localhost:8100/notices/9098",
                  title="[가상] 분류 없는 해커톤", body_html="<p>해커톤</p>", body_text="해커톤", site_category="알수없음", now=NOW)
    db.flush()
    ctx = ToolContext(session=db, enabled_sources=["mock_site"], clock=CLOCK, school_names=("가상대학교",),
                      profile=UserProfile(), user_texts=[])
    found, _ = run_tool(ctx, "search_notices", {"keywords": "해커톤", "categories": ["공모전"]})
    rows = {r["notice_id"]: r for r in found["results"]}
    assert rows["mock_site:9099"]["category"] == "공모전" and rows["mock_site:9099"]["analysis_state"] == "missing"
    assert "mock_site:9098" not in rows
    other, _ = run_tool(ctx, "search_notices", {"keywords": "해커톤", "categories": ["기타"]})
    assert [r["notice_id"] for r in other["results"]] == ["mock_site:9098"]
    detail, _ = run_tool(ctx, "get_notice_detail", {"notice_id": "mock_site:9099"})
    assert detail["category"] == "공모전"
