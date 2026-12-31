"""규칙 엔진 단위 테스트(DB·API 불필요). 데이터에 없는 표현도 포함해 과적합을 점검한다."""

from datetime import date

import pytest

from backend.agent.eligibility import evaluate, parse_item
from backend.agent.profile import UserProfile

S = ("가상대학교", "본교")
REF = date(2026, 12, 28)
CS3 = dict(department="컴퓨터공학과", year=3, enrollment="재학", degree="학부", school_member=True)


def ev(texts, limits=None, **profile):
    items = [{"text": t, "source": "body", "quote": t} for t in texts]
    return evaluate(items, UserProfile(**profile), ref=REF, school_names=S, limits=limits)


def kinds(text):
    return [r.kind for r in parse_item(text, S).reqs]


def test_three_states_basic():
    assert ev(["가상대학교 학부 재학생(휴학생 제외)"], **CS3).verdict == "eligible"
    assert ev(["4학년 재학생 및 졸업생"], **CS3).verdict == "ineligible"
    assert ev(["직전 학기 평점평균 3.8 이상"], **CS3).verdict == "unknown"


def test_unprovided_info_is_never_guessed():
    r = ev(["가상대학교 학부 재학생"], department="컴퓨터공학과", year=3, enrollment="재학")
    assert r.verdict == "unknown"
    assert set(r.missing_info) == {"본교 소속 여부", "학위 과정"}


def test_school_membership_not_assumed_and_stated_false_fails():
    assert ev(["본교 재학생"], year=3, enrollment="재학").verdict == "unknown"
    assert ev(["본교 재학생"], enrollment="재학", school_member=False).verdict == "ineligible"


def test_graduation_not_inferred_from_year():
    r = ev(["2027년 8월 이전 졸업(예정)자"], **CS3)
    assert r.verdict == "unknown" and "졸업(예정) 시기" in r.missing_info
    assert ev(["2027년 8월 이전 졸업(예정)자"], **CS3, graduation="2028-02").verdict == "ineligible"
    assert ev(["2027년 8월 이전 졸업(예정)자"], **CS3, graduation="2027-02").verdict == "eligible"
    # 이미 졸업했고 기한이 기준일 이후면 졸업 시기를 몰라도 충족
    assert ev(["2027년 8월 이전 졸업(예정)자"], enrollment="졸업").verdict == "eligible"


def test_graduates_within_years():
    assert ev(["졸업 후 2년 이내 졸업생"], enrollment="졸업", graduation="2025-02").verdict == "eligible"
    assert ev(["졸업 후 2년 이내 졸업생"], enrollment="졸업", graduation="2023-02").verdict == "ineligible"
    assert ev(["졸업 후 2년 이내 졸업생"], enrollment="졸업").verdict == "unknown"
    assert ev(["졸업 후 2년 이내 졸업생"], **CS3).verdict == "ineligible"


def test_population_union_and_year_applies_to_enrolled_only():
    assert ev(["4학년 재학생 및 졸업생"], enrollment="졸업").verdict == "eligible"
    assert ev(["4학년 재학생 및 졸업생"], enrollment="재학", year=4).verdict == "eligible"
    assert ev(["재학생 또는 휴학생"], enrollment="휴학").verdict == "eligible"
    assert ev(["학부 재학생(휴학생 제외)"], enrollment="휴학", degree="학부").verdict == "ineligible"


def test_major_free_is_no_restriction_and_preference_is_not_required():
    r = ev(["전공 무관(데이터 분석 경험자 우대)"], department="경영학과")
    assert r.verdict == "eligible" and r.preferences == ["데이터 분석 경험자 우대"]
    assert ev(["전공 무관"]).verdict == "eligible"


def test_department_groups():
    assert ev(["인문·사회·예술계열 재학생(컴퓨터·소프트웨어·인공지능 관련 학과 제외)"], **CS3).verdict == "ineligible"
    assert ev(["인문·사회·예술계열 재학생(컴퓨터·소프트웨어·인공지능 관련 학과 제외)"],
              department="경영학과", enrollment="재학").verdict == "eligible"
    # 표에 없는 학과는 판단 불가
    r = ev(["이공계열 재학생"], department="미래융합학부", enrollment="재학")
    assert r.verdict == "unknown" and any("학과군 표에 없는" in c.reason for c in r.checks)
    # 계열은 명확히 다르면 불가, '관련 학과'는 범위가 모호하므로 판단 불가
    assert ev(["이공계열 재학생"], department="경영학과", enrollment="재학").verdict == "ineligible"
    assert ev(["컴퓨터공학·소프트웨어·인공지능 관련 학과 학부생"], department="경영학과", degree="학부").verdict == "unknown"
    assert ev(["컴퓨터공학·소프트웨어·인공지능 관련 학과 학부생"], department="인공지능학과", degree="학부").verdict == "eligible"


def test_unrecognized_phrase_becomes_unknown_not_ignored():
    for t in ("가상대학교 재학생(겨울방학 중 근무 가능자)", "해외여행 결격 사유가 없는 자", "가상대학교 등록 동아리",
              "기초생활수급자 또는 차상위계층 재학생", "군 복무를 마친 재학생"):
        r = ev([t], **CS3)
        assert r.verdict == "unknown", t
        assert any(c.result == "unknown" for c in r.checks), t


def test_required_team_composition_unconfirmed_makes_final_unknown():
    r = ev(["2~3명으로 구성된 팀(팀원 전원 가상대학교 소속)", "팀원 중 1명 이상은 2학년 이상"], **CS3)
    assert r.personal_verdict == "eligible"            # 개인 자격은 충족
    assert r.team_status == "unconfirmed" and r.verdict == "unknown"
    assert "팀 구성 요건" in r.missing_info
    team = {t["condition"]: t["result"] for t in r.team_requirements}
    assert team == {"팀원 전원이 본교 소속이어야 함": "unconfirmed", "2~3명 팀 구성 필요": "unconfirmed",
                    "팀원 중 1명 이상 2학년 이상": "pass"}
    # 개인 자격 항목에는 팀 요건이 섞이지 않는다
    assert {c.condition for c in r.checks if c.scope == "personal"} == {"본교 소속"}


def test_personal_failure_dominates_team_requirements():
    r = ev(["가상대학교 재학생으로 구성된 팀(2~5명)", "팀 대표자는 3학년 이상"], **{**CS3, "enrollment": "졸업"})
    assert r.personal_verdict == "ineligible" and r.verdict == "ineligible"


def test_team_year_alone_satisfied_by_self_is_confirmed():
    r = ev(["가상대학교 재학생", "팀 대표자는 3학년 이상"], **CS3)
    assert r.team_status == "confirmed" and r.verdict == "eligible"
    r1 = ev(["가상대학교 재학생", "팀 대표자는 3학년 이상"], **{**CS3, "year": 1})
    assert r1.team_status == "unconfirmed" and r1.verdict == "unknown" and r1.personal_verdict == "eligible"


def test_optional_team_participation_is_not_a_team_requirement():
    for t in ("개인 또는 팀(최대 4명) 참가 가능", "개인 또는 5명 이내 팀", "개인 참가만 가능(1인 1작품)"):
        r = ev(["가상대학교 재학생", t], **CS3)
        assert r.team_status == "none" and r.verdict == "eligible", t


def test_club_unit_application_stays_unknown():
    r = ev(["5명 이상으로 구성된 가상대학교 취업 준비 동아리"], **CS3)
    assert r.verdict == "unknown" and r.team_status == "unconfirmed"


def test_or_between_different_kinds_is_ambiguous():
    pi = parse_item("3학년 이상 또는 평점 4.0 이상", S)
    assert pi.ambiguous
    assert ev(["3학년 이상 또는 평점 4.0 이상"], **CS3).verdict == "unknown"
    assert not parse_item("TOEIC 700점 이상 또는 이에 준하는 성적", S).ambiguous


def test_language_and_gpa():
    t = "TOEIC 750점 이상 또는 이에 준하는 공인 영어성적 보유"
    assert ev([t], language_scores=[{"test": "TOEIC", "score": 800}]).verdict == "eligible"
    assert ev([t], language_scores=[{"test": "토익", "score": 700}]).verdict == "unknown"  # 상응 성적 가능성
    assert ev(["TOEIC 750점 이상"], language_scores=[{"test": "TOEIC", "score": 700}]).verdict == "ineligible"
    assert ev(["직전 학기 평점평균 3.5 이상"], gpa=3.6).verdict == "eligible"
    assert ev(["직전 학기 평점평균 3.5 이상"], gpa=3.2).verdict == "ineligible"
    assert ev(["누적 이수학점 90학점 이상"], **CS3).verdict == "unknown"


def test_limits_block_definite_verdicts():
    assert ev(["4학년 재학생"], limits=["오래된 분석"], **CS3).verdict == "unknown"
    assert ev(["재학생"], limits=["첨부 실패"], enrollment="재학").verdict == "unknown"
    assert ev([], **CS3).verdict == "unknown"


def test_graduate_student_and_year_rule():
    assert ev(["이공계열 대학원생(석사·박사과정)"], **CS3).verdict == "ineligible"
    assert ev(["2~4학년 재학생"], enrollment="재학", degree="대학원").verdict == "unknown"


def test_duplicate_items_across_sources_counted_once():
    items = [{"text": "가상대학교 재학생", "source": "body"}, {"text": "가상대학교  재학생", "source": "attachment:a.pdf"}]
    r = evaluate(items, UserProfile(**CS3), ref=REF, school_names=S)
    assert len([c for c in r.checks if c.condition == "본교 소속"]) == 1


@pytest.mark.parametrize("text,expected", [
    ("1~3학년 재학생", ["year", "enrollment"]),
    ("개인 참가만 가능(1인 1작품)", ["info", "info"]),
    ("이공계열 대학원생(석사·박사과정)", ["department", "degree"]),
])
def test_parse_kinds(text, expected):
    assert kinds(text) == expected


# ── elig-r3: 제외·부정·포함, AND/OR, 성적 범위, 학과 표, 미해석 표현 안전장치 ─────────────────
# (평가 사례 파일과 다른 표현을 쓴다. 기대값은 판정 원칙에서 나온다.)

def V(texts, **over):
    return ev(texts, **{**CS3, **over}).verdict


@pytest.mark.parametrize("text,year,expected", [
    ("2, 3학년 학생", 3, "eligible"), ("2, 3학년 학생", 4, "ineligible"),
    ("1학년·2학년 재학생", 3, "ineligible"), ("3학년과 4학년", 4, "eligible"),
])
def test_year_lists_are_sets_not_last_year(text, year, expected):
    assert V([text], year=year) == expected


@pytest.mark.parametrize("text,year,expected", [
    ("3학년은 신청 불가", 3, "ineligible"), ("3학년은 신청 불가", 2, "eligible"),
    ("2학년을 제외한 학부생", 2, "ineligible"), ("2학년을 제외한 학부생", 4, "eligible"),
])
def test_year_exclusion_is_not_read_as_only(text, year, expected):
    assert V([text], year=year) == expected


@pytest.mark.parametrize("text,enrollment,expected", [
    ("졸업생 지원 불가", "재학", "eligible"), ("졸업생 지원 불가", "졸업", "ineligible"),
    ("휴학생은 참여할 수 없음", "휴학", "ineligible"), ("휴학생은 참여할 수 없음", "재학", "eligible"),
    ("졸업생도 참여 가능", "재학", "eligible"), ("졸업생도 참여 가능", "졸업", "eligible"),
    ("졸업생도 참여 가능", "휴학", "ineligible"),
])
def test_enrollment_negation_and_also(text, enrollment, expected):
    assert V([text], enrollment=enrollment) == expected


def test_degree_exclusion():
    assert V(["학부생은 제외"], degree="학부") == "ineligible"
    assert V(["학부생은 제외"], degree="대학원", year=None) == "eligible"


@pytest.mark.parametrize("text,scores,expected", [
    ("TOEFL 90 이상과 IELTS 6.5 이상", [("TOEFL", 95), ("IELTS", 7)], "eligible"),
    ("TOEFL 90 이상과 IELTS 6.5 이상", [("TOEFL", 95)], "unknown"),
    ("TOEFL 90 이상과 IELTS 6.5 이상", [("TOEFL", 95), ("IELTS", 6)], "ineligible"),
    ("TEPS 300 이상 또는 TOEIC 650 이상", [("TOEIC", 700)], "eligible"),
    ("TEPS 300 이상 또는 TOEIC 650 이상", [("TOEIC", 600), ("TEPS", 250)], "ineligible"),
    ("TOEIC 700 이상 및 TOEFL 80 이상 또는 IELTS 6.0 이상", [("TOEIC", 900)], "unknown"),
])
def test_language_and_or(text, scores, expected):
    ls = [{"test": t, "score": s} for t, s in scores]
    assert V([text], language_scores=ls) == expected


def test_generic_language_requirement_is_not_dropped():
    assert V(["어학 성적 소지자"]) == "unknown"
    assert V(["어학 성적 소지자"], language_scores=[{"test": "TOEIC", "score": 500}]) == "eligible"


@pytest.mark.parametrize("text,gpa,expected", [
    ("직전 학기 평점평균 3.2 이상", 3.5, "eligible"), ("직전 학기 평점평균 3.2 이상", 3.0, "ineligible"),
    ("평균 평점 3.2 이상", 4.0, "unknown"), ("누적 평점평균 3.2 이상", 4.0, "unknown"),
    ("졸업 평점 3.0 이상", 4.0, "unknown"), ("직전 학기 평점 3.0/4.3 이상", 4.0, "unknown"),
])
def test_gpa_scope_is_not_guessed(text, gpa, expected):
    assert V([text], gpa=gpa) == expected


def test_graduation_window_means_graduates():
    assert V(["졸업 후 5년 이내"]) == "ineligible"
    assert V(["재학생 및 졸업 후 1년 이내 졸업생"], enrollment="졸업", graduation="2026-02") == "eligible"


def test_department_table_is_exact_not_substring():
    from backend.agent.departments import college_of_department, groups_of_department
    assert groups_of_department("물리치료학과") == set() and college_of_department("수학교육과") is None
    assert "이공계열" in groups_of_department("기계공학과") and college_of_department("경영학과") == "경상대학"
    assert V(["이공계열 학부생"], department="물리치료학과") == "unknown"
    assert V(["인문대학 소속 학생"], department="국어국문학과") == "eligible"
    assert V(["인문대학 소속 학생"]) == "ineligible"
    assert V(["간호대학 학생"]) == "unknown"  # 표에 없는 단과대학은 해석하지 않음


@pytest.mark.parametrize("text", ["전공 구분 없음", "전공에 관계없이 참여", "모든 전공 학생"])
def test_no_major_limit_phrases(text):
    assert V([text], department="경영학과") == "eligible"


@pytest.mark.parametrize("text,over", [
    ("2학년 이상(편입생은 제외)", {"year": 1}),      # 해석 못 한 제외 표현 → 학년 미달이어도 단정하지 않음
    ("재학생(단, 휴학 예정자 포함)", {}),
    ("3학년 이상 (외국인 유학생 불가)", {}),
])
def test_unresolved_modifier_keeps_whole_item_unknown(text, over):
    assert V([text], **over) == "unknown"


def test_engine_version_r4():
    assert ev(["재학생"], **CS3).engine_version == "elig-r4"
