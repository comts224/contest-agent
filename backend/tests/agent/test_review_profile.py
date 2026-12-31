"""PR #1 리뷰 회귀: 사용자 조건의 부정·가정·다른 사람 표현, 잘못된 숫자 근거, 정정 후 최신 발화 우선."""

import pytest

from backend.agent.profile import grounded_fields

S = ("가상대학교", "본교")

reject_cases = [
 (["휴학생이 아니라 재학 중이에요"], {"enrollment": "휴학"}),
 (["휴학할까 고민 중이에요"], {"enrollment": "휴학"}),
 (["재학생은 아니고 졸업했어요"], {"enrollment": "재학"}),
 (["대학원생 아니고 학부생이에요"], {"degree": "대학원"}),
 (["가상대학교 학생은 아니에요, 타 학교예요"], {"school_member": True}),
 (["동생이 2학년인데 저는 4학년이에요"], {"year": 2}),
 (["3학년 아니고 4학년이에요"], {"year": 3}),
 (["컴퓨터공학과는 아니고 경영학과예요"], {"department": "컴퓨터공학과"}),
 (["3학년이고 토익 800점이에요"], {"gpa": 3.0}),
 (["3학년이고 평점은 몰라요"], {"gpa": 3.0}),
 (["토익 없고 평점 4.0이에요"], {"language_scores": [{"test": "TOEIC", "score": 4}]}),
 (["토익 900점 목표로 공부 중이에요"], {"language_scores": [{"test": "토익", "score": 900}]}),
 (["평점 3.5/4.5예요"], {"gpa": 4.5}),
 (["2027년 2월에 공모전 마감이던데 저는 3학년이에요"], {"graduation": "2027-02"}),
 (["저 3학년이에요", "아 잘못 말했어요, 4학년이에요"], {"year": 3}),
 (["컴퓨터공학과예요", "아 전과해서 지금은 경영학과예요"], {"department": "컴퓨터공학과"}),
]

accept_cases = [
 (["휴학생이 아니라 재학 중이에요"], {"enrollment": "재학"}),
 (["재학생은 아니고 졸업했어요"], {"enrollment": "졸업"}),
 (["대학원생 아니고 학부생이에요"], {"degree": "학부"}),
 (["가상대학교 학생은 아니에요, 타 학교예요"], {"school_member": False}),
 (["동생이 2학년인데 저는 4학년이에요"], {"year": 4}),
 (["3학년 아니고 4학년이에요"], {"year": 4}),
 (["컴퓨터공학과는 아니고 경영학과예요"], {"department": "경영학과"}),
 (["3학년이고 토익 800점이에요"], {"year": 3, "language_scores": [{"test": "토익", "score": 800}]}),
 (["토익 없고 평점 4.0이에요"], {"gpa": 4.0}),
 (["평점 3.5/4.5예요"], {"gpa": 3.5}),
 (["저 3학년이에요", "아 잘못 말했어요, 4학년이에요"], {"year": 4}),
 (["나는 컴퓨터공학과 3학년 재학생이야"], {"department": "컴퓨터공학과", "year": 3, "enrollment": "재학"}),
 (["가상대학교 학부생이고 2027년 2월 졸업 예정이야", "토익 800점 있어"], {"school_member": True, "degree": "학부", "graduation": "2027-02", "language_scores": [{"test": "토익", "score": 800}]}),
 (["직전 학기 평점 3.8이고 TOEIC 850점 있어요"], {"gpa": 3.8, "language_scores": [{"test": "TOEIC", "score": 850}]}),
 (["저는 본교 소프트웨어학과 2학년 휴학생입니다"], {"school_member": True, "department": "소프트웨어학과", "year": 2, "enrollment": "휴학"}),
 (["작년 2월에 졸업했어요, 2026년 2월 졸업이에요"], {"enrollment": "졸업", "graduation": "2026-02"}),
]

EDGE = [
    (["재학 중인데 휴학은 안 했어요"], {"enrollment": "재학"}, True),
    (["휴학 안 했어요"], {"enrollment": "휴학"}, False),
    (["저는 3학년이면서 휴학생이에요"], {"year": 3, "enrollment": "휴학"}, True),
    (["3학년도 지원 가능해요?"], {"year": 3}, False),
    (["3학년이면 지원돼요?"], {"year": 3}, False),
    (["다음 학기에 휴학할 예정이고 지금은 재학 중이에요"], {"enrollment": "재학"}, True),
    (["다음 학기에 휴학할 예정이고 지금은 재학 중이에요"], {"enrollment": "휴학"}, False),
    (["저는 재학생이에요", "휴학은 안 했어요"], {"enrollment": "재학"}, True),
    (["저는 재학생이에요", "아 지금은 휴학 중이에요"], {"enrollment": "재학"}, False),
]


@pytest.mark.parametrize("texts,prop", reject_cases)
def test_rejects_negated_hypothetical_other_person_or_corrected(texts, prop):
    ok, rej = grounded_fields(prop, texts, S)
    assert ok == {} and set(rej) == set(prop)


@pytest.mark.parametrize("texts,prop", accept_cases)
def test_accepts_stated_values(texts, prop):
    ok, rej = grounded_fields(prop, texts, S)
    assert ok == prop, rej


@pytest.mark.parametrize("texts,prop,accepted", EDGE)
def test_edge_cases(texts, prop, accepted):
    ok, _ = grounded_fields(prop, texts, S)
    assert (ok == prop) is accepted
