"""12/31 독립 검증 회귀: 규칙을 모르는 작성자가 명세만 보고 만든 사례 중 엔진이 틀렸던 표현.

잘못된 지원 불가(단서가 붙은 제외·괄호가 든 우대·숨은 '포함'), 잘못된 지원 가능(박사과정만 대상),
불필요한 판단 불가(흔한 문형)를 고친 뒤의 기대값이다. 확실하지 않은 조건은 판단 불가로 둔다.
"""

from datetime import date

import pytest

from backend.agent.eligibility import ENGINE_VERSION, evaluate
from backend.agent.profile import UserProfile

S = ("가상대학교", "본교")


def run(items, **p):
    return evaluate([{"text": t, "source": "body"} for t in items], UserProfile(**p), ref=date(2026, 12, 28), school_names=S)


ME = dict(school_member=True, enrollment="재학")
cases = [
    # 잘못된 지원 불가였던 사례
    ("단서가 붙은 제외(졸업학기 재학생)", ["본교 재학생(단, 졸업학기 재학생은 제외)"], {**ME, "year": 4}, "unknown"),
    ("단서 없는 제외는 그대로", ["본교 학생(단, 휴학생은 제외)"], {**ME, "enrollment": "휴학"}, "ineligible"),
    ("괄호가 든 우대 절", ["본교 재학생", "저학년(1~2학년) 우대"], {**ME, "year": 4}, "eligible"),
    ("복수전공자 포함(확인 불가)", ["인문·사회계열 학과 재학생(복수전공자 포함)"], {**ME, "department": "컴퓨터공학과"}, "unknown"),
    ("'단, 4학년은 제외'는 계속 제외", ["본교 재학생 및 휴학생(단, 4학년은 제외)"], {**ME, "year": 4}, "ineligible"),
    # 잘못된 지원 가능이었던 사례
    ("박사과정만 대상 / 대학원생", ["본교 박사과정 재학생"], {**ME, "degree": "대학원"}, "unknown"),
    ("석사·박사 과정 / 대학원생", ["본교 석사·박사 과정 재학생"], {**ME, "degree": "대학원"}, "eligible"),
    ("박사과정 / 학부생", ["본교 박사과정 재학생"], {**ME, "degree": "학부"}, "ineligible"),
    # 불필요한 판단 불가였던 사례
    ("'~중 ~인 자'", ["본교 재학생 중 직전 학기 평점 3.5 이상인 자"], {**ME, "gpa": 3.8}, "eligible"),
    ("'~중 ~인 자' 미달", ["본교 재학생 중 직전 학기 평점 3.5 이상인 자"], {**ME, "gpa": 3.2}, "ineligible"),
    ("TOEIC 또는 TOEFL iBT", ["TOEIC 800점 이상 또는 TOEFL iBT 90점 이상"],
     {"language_scores": [{"test": "TOEIC", "score": 850}]}, "eligible"),
    ("TOEFL iBT 미달", ["TOEFL iBT 90점 이상"], {"language_scores": [{"test": "TOEFL", "score": 80}]}, "ineligible"),
    ("졸업예정 시기 일치", ["2027년 2월 졸업예정자"], {"enrollment": "재학", "graduation": "2027-02"}, "eligible"),
    ("졸업예정 시기 다름", ["2027년 2월 졸업예정자"], {"enrollment": "재학", "graduation": "2027-08"}, "ineligible"),
    ("졸업예정 시기 모름(학년으로 추정 금지)", ["2027년 2월 졸업예정자"], {"enrollment": "재학", "year": 4}, "unknown"),
    ("수료생 지원 불가 / 재학", ["본교 대학원 재학생", "수료생 지원 불가"], {**ME, "degree": "대학원"}, "eligible"),
    ("팀 최대 4인(개인 가능)", ["본교 재학생으로 개인 또는 팀(최대 4인) 참가 가능"], ME, "eligible"),
    ("'~에 한함'", ["가상대학교에 재학 중인 학부생에 한함"], {**ME, "degree": "학부"}, "eligible"),
    ("'~에 한함' / 대학원생", ["가상대학교에 재학 중인 학부생에 한함"], {**ME, "degree": "대학원"}, "ineligible"),
]


@pytest.mark.parametrize("name,items,profile,expected", cases, ids=[c[0] for c in cases])
def test_verify_cases(name, items, profile, expected):
    assert run(items, **profile).verdict == expected


def test_engine_version():
    assert ENGINE_VERSION == "elig-r5"
