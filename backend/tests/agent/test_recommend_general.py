"""최종 추천에서 일반 공지 누락 방지(실제 Gemini 검증 Q2 후속): 본인 자격을 말한 것만으로 그 자격과 관계없는
일반 공지가 카드에서 모두 빠지지 않게 한다. 필수 검색 조건·지원 불가 제외·카드 상한(10)·건수 안내는 그대로."""

import pytest

from backend.agent.controller import SUPPLEMENT_REASON, AgentSession
from backend.agent.intent import self_terms
from backend.agent.profile import UserProfile
from backend.tests.agent.helpers import add_notice, call, make_agent, resp


def _final(*ids, message="장학금 공지를 안내해 드립니다."):
    return resp(call("final_answer", "f", message=message,
                     recommendations=[{"notice_id": f"mock_site:{i}", "reason": "질문과 관련된 공지예요."} for i in ids],
                     follow_up_questions=[]))


def _seed_scholarships(db):
    add_notice(db, "7001", "[가상] 성적우수 장학금", "장학", items=["가상대학교 재학생", "직전 학기 평점 3.5 이상"],
               body="성적 우수 학생 장학금. 지원 자격: 가상대학교 재학생, 직전 학기 평점 3.5 이상")
    add_notice(db, "7002", "[가상] 저소득층 학생 생활비 장학금", "장학", items=["기초생활수급자 또는 차상위계층 가상대학교 재학생"],
               body="저소득층 학생 생활비 장학금. 지원 자격: 기초생활수급자 또는 차상위계층 가상대학교 재학생")
    add_notice(db, "7003", "[가상] 긴급 생계 지원 장학금", "장학", items=["가계 곤란을 겪는 가상대학교 재학생"],
               body="경제적 어려움을 겪는 학생 지원. 지원 자격: 가계 곤란을 겪는 가상대학교 재학생")
    add_notice(db, "7004", "[가상] 근로장학생 모집", "장학", items=["가상대학교 재학생"],
               body="교내 근로 장학생 모집. 지원 자격: 가상대학교 재학생")


def _ids(out):
    return [c["notice_id"].split(":")[1] for c in out.cards]


@pytest.mark.parametrize("text,expected", [
    ("저는 저소득층인데 장학금 알려줘", ["저소득층"]),
    ("저는 다문화가정 출신이라서 장학금 찾아요", ["다문화가정"]),
    ("저는 컴퓨터공학과인데 공모전 알려줘", ["컴퓨터공학과"]),
    ("저소득층 대상 장학금 알려줘", []),                         # 필수 검색 조건
    ("저는 저소득층인데 저소득층 대상 장학금만 알려줘", []),        # 본인 자격이면서 필수로도 말함 → 필수
    ("제 동생이 저소득층인데 장학금 알려줘", []),                  # 다른 사람
    ("저는 저소득층은 아닌데 장학금 알려줘", []),                  # 부정
    ("저는 학생인데 장학금 알려줘", []),                          # 너무 넓은 말
    ("이야기 대회 알려줘", []),
])
def test_self_terms(text, expected):
    assert self_terms(text) == expected


def test_q2_live_replay_general_scholarships_are_added_to_cards(db):
    """실제 Gemini 검증 Q2 재현: 검색은 4건(분류 장학만)인데 모델이 소득 관련 7002·7003만 추천."""
    _seed_scholarships(db)
    script = [resp(call("search_notices", "s", categories=["장학"])), _final("7002", "7003")]
    agent, _ = make_agent(db, script)
    out = agent.run(AgentSession(profile=UserProfile()), "저는 저소득층인데 장학금 알려줘")
    ids = _ids(out)
    assert ids[:2] == ["7002", "7003"]                       # 모델이 고른 순서는 앞에 그대로
    assert "7001" in ids and "7004" in ids                    # 소득 제한 없는 일반 장학금도 카드에
    assert len(ids) == 4
    added = [c for c in out.cards if c["notice_id"] in ("mock_site:7001", "mock_site:7004")]
    assert all(c["reason"] == SUPPLEMENT_REASON for c in added)
    assert out.message.startswith("검색 결과 4건을 모두 표시합니다.")   # 건수 안내는 실제 카드 기준
    assert "일반 공지 2건도 함께 표시합니다" in out.message
    final = next(t for t in out.trace if t.get("type") == "final")
    assert final["supplemented"] == 2


def test_model_put_self_term_in_keywords_code_relaxes_and_supplements(db):
    """모델이 '저소득층'을 keywords에 넣고 7002만 추천해도: 검색은 코드가 넓히고, 카드에 일반 공지가 들어간다."""
    _seed_scholarships(db)
    script = [resp(call("search_notices", "s", keywords="저소득층 장학금")), _final("7002")]
    agent, _ = make_agent(db, script)
    out = agent.run(AgentSession(profile=UserProfile()), "저는 저소득층인데 장학금 알려줘")
    ids = _ids(out)
    assert ids[0] == "7002" and {"7001", "7004"} <= set(ids)
    assert "좁히지 않았습니다" in out.message                   # 기존 안내 문장 유지


@pytest.mark.parametrize("message,keywords", [
    ("저소득층 대상 장학금 알려줘", "저소득층 장학금"),
    ("저는 저소득층인데 저소득층 대상 장학금만 알려줘", "저소득층 장학금"),
])
def test_required_condition_is_not_widened_by_supplement(db, message, keywords):
    _seed_scholarships(db)
    script = [resp(call("search_notices", "s", keywords=keywords)), _final("7002")]
    agent, _ = make_agent(db, script)
    out = agent.run(AgentSession(profile=UserProfile()), message)
    assert _ids(out) == ["7002"] and "일반 공지" not in out.message


def test_no_self_statement_keeps_model_selection(db):
    """본인 자격을 말하지 않았으면 모델이 고른 카드만(일반 검색 동작 변화 없음)."""
    _seed_scholarships(db)
    script = [resp(call("search_notices", "s", categories=["장학"])), _final("7002")]
    agent, _ = make_agent(db, script)
    out = agent.run(AgentSession(profile=UserProfile()), "장학금 중에 생활비 지원 알려줘")
    assert _ids(out) == ["7002"] and out.message.startswith("검색 결과 4건 중 1건을 표시합니다.")


def test_ineligible_general_notice_is_not_added(db):
    """휴학생이 '저는 저소득층인데'라고 하면: 재학생 대상 일반 장학금은 규칙 엔진이 지원 불가 → 억지로 더하지 않는다."""
    add_notice(db, "7002", "[가상] 저소득층 학생 생활비 장학금", "장학", items=["기초생활수급자 또는 차상위계층 가상대학교 재학생"],
               body="저소득층 학생 생활비 장학금. 지원 자격: 기초생활수급자 또는 차상위계층 가상대학교 재학생")
    add_notice(db, "7004", "[가상] 근로장학생 모집", "장학", items=["가상대학교 재학생"], body="지원 자격: 가상대학교 재학생")
    add_notice(db, "7020", "[가상] 도서 구입비 장학금", "장학", items=["전공 무관"], body="지원 자격: 전공 무관")
    script = [resp(call("search_notices", "s", categories=["장학"])), _final("7002")]
    agent, _ = make_agent(db, script)
    out = agent.run(AgentSession(profile=UserProfile(enrollment="휴학")), "저는 저소득층인데 장학금 알려줘")
    assert _ids(out) == ["7002", "7020"]                      # 7004(재학생 대상, 휴학 → 지원 불가)는 더하지 않음
    assert out.message.startswith("검색 결과 3건 중 2건을 표시합니다.")


def test_profile_expressible_self_statement_keeps_model_selection(db):
    """학과·학년·재학 같은 자격은 규칙 엔진이 카드에서 판정하므로 보충하지 않는다(기존 동작 유지)."""
    add_notice(db, "7005", "[가상] 소프트웨어 공모전", "공모전", items=["컴퓨터공학과 재학생"], body="지원 자격: 컴퓨터공학과 재학생")
    add_notice(db, "7006", "[가상] 아이디어 공모전", "공모전", items=["가상대학교 재학생"], body="지원 자격: 가상대학교 재학생")
    script = [resp(call("search_notices", "s", categories=["공모전"])), _final("7005", message="공모전을 안내해 드립니다.")]
    agent, _ = make_agent(db, script)
    out = agent.run(AgentSession(profile=UserProfile(department="컴퓨터공학과")), "저는 컴퓨터공학과인데 공모전 알려줘")
    assert _ids(out) == ["7005"] and "일반 공지" not in out.message


def test_supplement_respects_card_limit_and_counts(db):
    from datetime import date
    add_notice(db, "7100", "[가상] 저소득층 주거 장학금", "장학", end=date(2026, 12, 31), items=["차상위계층 가상대학교 재학생"],
               body="저소득층 주거 장학금. 지원 자격: 차상위계층 가상대학교 재학생")
    for i in range(1, 12):
        add_notice(db, f"71{i:02d}", f"[가상] 일반 장학금 {i}호", "장학", items=["가상대학교 재학생"],
                   body="지원 자격: 가상대학교 재학생")
    script = [resp(call("search_notices", "s", categories=["장학"])), _final("7100")]
    agent, _ = make_agent(db, script)
    out = agent.run(AgentSession(profile=UserProfile()), "저는 저소득층인데 장학금 알려줘")
    assert len(out.cards) == 10 and _ids(out)[0] == "7100"    # 상한 10
    assert out.message.startswith("검색 결과 12건 중 10건을 표시합니다.")
    assert "일반 공지 9건도 함께 표시합니다" in out.message


def test_no_cards_from_model_means_no_supplement(db):
    """모델이 공지를 추천하지 않은 답(질문 되묻기 등)에는 카드를 만들어 넣지 않는다."""
    _seed_scholarships(db)
    script = [resp(call("search_notices", "s", categories=["장학"])), _final()]
    agent, _ = make_agent(db, script)
    out = agent.run(AgentSession(profile=UserProfile()), "저는 저소득층인데 장학금 알려줘")
    assert out.cards == []
