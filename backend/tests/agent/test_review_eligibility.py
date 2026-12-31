"""PR #1 리뷰 회귀: 지원 자격의 포함·대안·우대 조건, 같은 종류 대상의 나열, 별도 항목의 포함 표현.

확실하게 해석할 수 없는 조건은 지원 가능·불가로 단정하지 않고 판단 불가(unknown)로 둔다.
"""

from datetime import date

import pytest

from backend.agent.eligibility import evaluate
from backend.agent.profile import UserProfile

S = ("가상대학교", "본교")
BASE = dict(department="컴퓨터공학과", year=3, enrollment="재학", degree="학부", school_member=True, gpa=3.5,
            language_scores=[{"test": "TOEIC", "score": 800}])


def run(items, **over):
    p = UserProfile(**{**BASE, **over})
    return evaluate([{"text": t, "source": "body"} for t in items], p, ref=date(2026, 12, 28), school_names=S)


cases = [
 ("교직원 및 학생 / 재학", ["교직원 및 학생"], {}, "eligible"),
 ("교직원 및 학생 / 휴학", ["교직원 및 학생"], {"enrollment": "휴학"}, "unknown"),
 ("재학생 + 휴학생 가능(별도) / 재학", ["가상대학교 재학생", "휴학생 가능"], {}, "eligible"),
 ("재학생 + 휴학생 가능(별도) / 휴학", ["가상대학교 재학생", "휴학생 가능"], {"enrollment": "휴학"}, "eligible"),
 ("재학생 + 휴학생 가능(별도) / 졸업", ["가상대학교 재학생", "휴학생 가능"], {"enrollment": "졸업"}, "ineligible"),
 ("재학생, 휴학생 가능(한 항목) / 휴학", ["재학생, 휴학생 가능"], {"enrollment": "휴학"}, "eligible"),
 ("휴학생 가능(단독) / 재학", ["휴학생 가능"], {}, "unknown"),
 ("공대·경상대 / 컴공", ["공과대학 및 경상대학 재학생"], {}, "eligible"),
 ("공대·경상대 / 경영", ["공과대학 및 경상대학 재학생"], {"department": "경영학과"}, "eligible"),
 ("공대 또는 경상대 / 경영", ["공과대학 또는 경상대학 재학생"], {"department": "경영학과"}, "eligible"),
 ("4학년 및 졸업생 우대 / 3학년", ["가상대학교 재학생", "4학년 및 졸업생 우대"], {}, "eligible"),
 ("평점 이거나 어학 / 평점 미달·토익 충족", ["직전 학기 평점 3.8 이상이거나 TOEIC 800점 이상인 자"], {}, "unknown"),
 ("평점 이거나 어학 / 둘 다 충족", ["직전 학기 평점 3.0 이상이거나 TOEIC 700점 이상인 자"], {}, "unknown"),
 ("4학년 재학생(졸업예정자 포함) / 졸업", ["4학년 재학생(졸업예정자 포함)"], {"enrollment": "졸업", "year": None}, "ineligible"),
 ("4학년 재학생(졸업예정자 포함) / 4학년", ["4학년 재학생(졸업예정자 포함)"], {"year": 4}, "eligible"),
 ("4학년은 가산점 / 3학년", ["가상대학교 재학생", "4학년은 가산점 부여"], {}, "eligible"),
 ("TOEIC 900 이상자 우대", ["가상대학교 재학생", "TOEIC 900 이상자 우대"], {}, "eligible"),
 ("평점 4.0 이상자 우대", ["가상대학교 재학생", "평점 4.0 이상자 우대"], {}, "eligible"),
 ("1~2학년 우대", ["가상대학교 재학생", "1~2학년 우대"], {}, "eligible"),
 ("우대 사항: 수상 경력자", ["가상대학교 재학생", "우대 사항: 해커톤 수상 경력자"], {}, "eligible"),
 ("저소득층 우선 선발", ["가상대학교 재학생", "저소득층 우선 선발"], {}, "eligible"),
 ("필수+우대 한 문장 / 3학년", ["3학년 이상 재학생으로 TOEIC 900점 이상자 우대"], {}, "eligible"),
 ("필수+우대 한 문장 / 2학년", ["3학년 이상 재학생으로 TOEIC 900점 이상자 우대"], {"year": 2}, "ineligible"),
 ("졸업예정자도 가능 / 재학", ["가상대학교 재학생(졸업예정자도 가능)"], {}, "eligible"),
 ("졸업예정자도 가능 / 졸업", ["가상대학교 재학생(졸업예정자도 가능)"], {"enrollment": "졸업", "year": None}, "ineligible"),
 ("휴학생 지원 불가 / 휴학", ["가상대학교 재학생", "휴학생은 지원할 수 없습니다"], {"enrollment": "휴학"}, "ineligible"),
 ("4학년 제외 / 3학년", ["가상대학교 재학생(4학년 제외)"], {}, "eligible"),
]


@pytest.mark.parametrize("name,items,over,want", cases, ids=[c[0] for c in cases])
def test_review_cases(name, items, over, want):
    r = run(items, **over)
    assert r.verdict == want, [(c.condition, c.result, c.reason) for c in r.checks]


def test_preferences_are_listed_not_required():
    r = run(["가상대학교 재학생", "4학년 및 졸업생 우대", "평점 4.0 이상자 우대", "우대 사항: 해커톤 수상 경력자"])
    assert r.verdict == "eligible"
    assert r.preferences == ["4학년 및 졸업생 우대", "평점 4.0 이상자 우대", "해커톤 수상 경력자 (우대)"]
    assert not any("학년" in c.condition or "평점" in c.condition for c in r.checks)


def test_required_part_of_mixed_sentence_is_kept():
    r = run(["3학년 이상 재학생으로 TOEIC 900점 이상자 우대"], year=2)
    assert any(c.condition == "학년: 3학년 이상" and c.result == "fail" for c in r.checks)
    assert r.preferences == ["TOEIC 900점 이상자 우대"]


def test_only_preferences_is_not_eligible_by_default():
    assert run(["4학년 및 졸업생 우대"]).verdict == "unknown"


def test_or_between_gpa_and_language_never_decides():
    for over in ({"gpa": 3.0, "language_scores": [{"test": "TOEIC", "score": 900}]},
                 {"gpa": 4.0, "language_scores": [{"test": "TOEIC", "score": 500}]},
                 {"gpa": 2.0, "language_scores": [{"test": "TOEIC", "score": 500}]}):
        r = run(["직전 학기 평점 3.5 이상이거나 TOEIC 800점 이상인 자"], **over)
        assert r.verdict == "unknown", over


def test_staff_and_students_graduate_not_included():
    assert run(["교직원 및 학생"], enrollment="졸업", year=None).verdict == "ineligible"


def test_separate_inclusion_item_merged_into_base():
    r = run(["가상대학교 재학생", "휴학생 가능"], enrollment="휴학")
    enroll = [c for c in r.checks if c.condition.startswith("재학 상태")]
    assert len(enroll) == 1 and enroll[0].result == "pass" and "휴학" in enroll[0].condition


def test_college_list_is_union():
    r = run(["공과대학 및 경상대학 재학생"], department="경영학과")
    col = next(c for c in r.checks if c.condition.startswith("소속 단과대학"))
    assert col.condition == "소속 단과대학: 공과대학·경상대학" and col.result == "pass"
