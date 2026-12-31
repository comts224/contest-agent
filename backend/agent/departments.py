"""학과 표 — 가상 데이터용(실제 학교의 학과 분류가 아니다).

사용자 학과명은 **표에 있는 학과명과 정확히 일치할 때만** 학과군·단과대학을 정한다.
학과명 일부 문자열(예: '물리치료학과'의 '물리')로 학과군을 추정하지 않는다. 표에 없는 학과는 판단하지 않는다(unknown).
실제 학교 데이터를 쓰게 되면 학교의 공식 학과·계열·단과대학 분류로 바꿔야 한다.
"""

from __future__ import annotations

import re

MOCK_TABLE_NOTE = "가상 데이터용 학과 표(실제 학교 학과 분류 아님)"

# 단과대학 → 소속 학과(정규화한 이름: 공백 제거, 끝의 '과·학과·학부·전공' 제거)
COLLEGES: dict[str, tuple[str, ...]] = {
    "공과대학": ("컴퓨터공학", "소프트웨어공학", "소프트웨어", "인공지능", "인공지능학", "전자공학", "전기공학",
              "기계공학", "건축공학", "토목공학", "신소재공학", "화학공학", "산업공학"),
    "자연과학대학": ("수학", "물리학", "화학", "생명과학", "통계학"),
    "인문대학": ("국어국문학", "영어영문학", "사학", "철학", "문헌정보학"),
    "사회과학대학": ("경제학", "행정학", "사회학", "정치외교학", "심리학", "사회복지학", "신문방송학"),
    "경상대학": ("경영학", "회계학", "무역학"),
    "예술대학": ("미술학", "음악학", "디자인학", "산업디자인학", "무용학"),
}

# 학과군 → 포함하는 단과대학 또는 학과
GROUP_COLLEGES: dict[str, tuple[str, ...]] = {
    "이공계열": ("공과대학", "자연과학대학"),
    "인문계열": ("인문대학",),
    "사회계열": ("사회과학대학", "경상대학"),
    "예술계열": ("예술대학",),
}
CS_AI_DEPTS = ("컴퓨터공학", "소프트웨어공학", "소프트웨어", "인공지능", "인공지능학")
CS_AI = "컴퓨터·소프트웨어·인공지능"

# 공지 표현의 낱말 → 학과군
PHRASE_TOKENS: dict[str, str] = {
    "컴퓨터": CS_AI, "컴퓨터공학": CS_AI, "소프트웨어": CS_AI, "인공지능": CS_AI, "ai": CS_AI, "sw": CS_AI,
    "이공": "이공계열", "인문": "인문계열", "사회": "사회계열", "예술": "예술계열",
}


def _c(s: str) -> str:
    return re.sub(r"\s+", "", s).lower()


def normalize_department(name: str | None) -> str | None:
    if not name:
        return None
    c = _c(name)
    return re.sub(r"(학부|전공|과)$", "", c) or None


def college_of_department(name: str | None) -> str | None:
    """사용자 학과명 → 단과대학. 표에 없으면 None."""
    n = normalize_department(name)
    return next((col for col, depts in COLLEGES.items() if n in depts), None) if n else None


def groups_of_department(name: str | None) -> set[str]:
    """사용자 학과명 → 학과군 집합. 표에 정확히 일치하는 학과가 없으면 빈 집합."""
    n = normalize_department(name)
    col = college_of_department(name)
    if not col:
        return set()
    groups = {g for g, cols in GROUP_COLLEGES.items() if col in cols}
    if n in CS_AI_DEPTS:
        groups.add(CS_AI)
    return groups


def known_college(phrase: str) -> str | None:
    """공지의 단과대학 표현('공과대학', '공대') → 표의 단과대학 이름. 모르면 None."""
    c = _c(phrase)
    if c == "공대":
        c = "공과대학"
    return c if c in COLLEGES else None


def groups_of_phrase(phrase: str) -> tuple[set[str], list[str]]:
    """공지의 학과 표현('컴퓨터공학·소프트웨어·인공지능', '인문·사회·예술') → (학과군, 해석 못 한 낱말)."""
    groups, unknown = set(), []
    for tok in re.split(r"[·,/\s]+|및|또는", phrase):
        t = _c(tok)
        t = re.sub(r"(계열|관련|학과|학부|전공)$", "", t)
        if not t:
            continue
        g = PHRASE_TOKENS.get(t)
        if g:
            groups.add(g)
        else:
            unknown.append(tok.strip())
    return groups, unknown
