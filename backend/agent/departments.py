"""학과군 표 — 가상 데이터용(실제 학교의 학과 분류가 아니다).

사용자 학과명과 공지의 학과·계열 표현을 같은 학과군으로 맞춰 본다. 표에 없는 학과·표현은 판단하지 않는다(unknown).
실제 학교 데이터를 쓰게 되면 학교의 공식 학과·계열 분류로 바꿔야 한다.
"""

from __future__ import annotations

import re

MOCK_TABLE_NOTE = "가상 데이터용 학과군 표(실제 학교 학과 분류 아님)"

# 학과군 → 사용자 학과명에 들어 있으면 그 학과군으로 보는 핵심어
GROUPS: dict[str, tuple[str, ...]] = {
    "컴퓨터·소프트웨어·인공지능": ("컴퓨터", "소프트웨어", "인공지능", "ai", "sw", "전산"),
    "이공계열": ("공학", "공과", "자연과학", "이학", "수학", "물리", "화학", "생명", "생물", "전자", "전기", "기계",
              "건축", "토목", "신소재", "통계", "컴퓨터", "소프트웨어", "인공지능", "전산"),
    "인문계열": ("국어국문", "국문", "영어영문", "영문", "사학", "철학", "문헌정보", "고고", "독어독문", "불어불문",
              "중어중문", "일어일문", "인문"),
    "사회계열": ("경영", "경제", "행정", "사회학", "정치", "심리", "법학", "회계", "무역", "신문방송", "미디어",
              "사회복지"),
    "예술계열": ("미술", "음악", "디자인", "무용", "연극", "영화", "예술"),
}

# 공지 표현의 낱말 → 학과군
PHRASE_TOKENS: dict[str, str] = {
    "컴퓨터": "컴퓨터·소프트웨어·인공지능", "컴퓨터공학": "컴퓨터·소프트웨어·인공지능",
    "소프트웨어": "컴퓨터·소프트웨어·인공지능", "인공지능": "컴퓨터·소프트웨어·인공지능",
    "ai": "컴퓨터·소프트웨어·인공지능", "sw": "컴퓨터·소프트웨어·인공지능",
    "이공": "이공계열", "인문": "인문계열", "사회": "사회계열", "예술": "예술계열",
}


def _c(s: str) -> str:
    return re.sub(r"\s+", "", s).lower()


def groups_of_department(name: str | None) -> set[str]:
    """사용자 학과명 → 학과군 집합. 표에 없으면 빈 집합."""
    if not name:
        return set()
    c = _c(name)
    return {g for g, keys in GROUPS.items() if any(k in c for k in keys)}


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
