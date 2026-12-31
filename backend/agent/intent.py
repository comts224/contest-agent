"""검색 낱말의 의도 구분(모델이 낸 search_notices 인자를 사용자 발화로 다시 확인하는 안전장치).

사용자 발화 속 조건은 세 가지다.
- 필수 검색 조건: '저소득층 대상', '토익 800점 이상이 필요한', '~만' → 공지에 그 낱말이 있어야 한다(지금과 같음).
- 본인 자격: '저는 저소득층인데', '3학년이에요' → 검색을 좁히지 않는다. 저장할 수 있는 항목은 set_user_profile로
  판정에 쓰고, 저장할 칸이 없는 자격은 판정에서 해석하지 못한 조건으로 남는다(그 조건이 있는 공지만 판단 보류).
- 관심 분야: 'AI에 관심 있는데' → 필수가 아니라 결과 순서만 앞으로.

판단은 낱말이 나온 가장 최근 발화에서 한다(후속 정정 반영). 같은 발화에 '대상·만·필요' 같은 표현이 하나라도 있으면
필수로 둔다(본인 자격과 동시에 있어도 필수 유지). 본인·관심 표현이 뚜렷하지 않거나 다른 사람 이야기·부정·가정이면
지금처럼 필수로 둔다(근거 없이 동작을 바꾸지 않음). 발화에 없는 낱말(모델이 고른 표현)도 그대로 둔다.
일반 낱말('프로그램'·'공지' 등)은 필수에서 빼되, 사용자가 그 낱말을 명시해 요청했으면('프로그램'이라는, 프로그램만) 둔다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

GENERIC_TERMS = frozenset({"프로그램", "공지", "공지사항", "공고", "안내", "정보", "관련", "소식"})

_NUM = r"(?:\d+(?:\.\d+)?\s*(?:점|학년)?\s*)?"
_NOUN = r"(?:인|의)?\s*(?:학생|계층|가구|가정|출신|자|생)?\s*"
_TARGET_AFTER = re.compile(
    rf"^\s*{_NUM}{_NOUN}(?:을|를|이|가|에게|으로|로)?\s*"
    r"(?:대상|전용|한정|위한|위해|우선|필요|필수|요구|해당자|이상|이하|만(?![가-힣]))")
_SELF_AFTER = re.compile(
    rf"^\s*{_NUM}(?:학생|계층|가구|가정|출신|전공)?\s*"
    r"(?:이고|이며|인데|이라서|라서|이라|이에요|예요|이예요|입니다|이야|이거든|이니까|이면서|에\s*해당|해당|임(?![가-힣]))")
_INTEREST_AFTER = re.compile(r"^\s*(?:쪽|분야|관련)?\s*(?:에|에도|이|가|을|를|도)?\s*(?:관심|흥미|좋아)")
_NEG_AFTER = re.compile(r"^\s*" + _NUM + r"(?:은|는|이|가|도)?\s*(?:아니|아닌|아님|아녜)")
_OTHER_BEFORE = re.compile(r"동생|친구|형이|형은|누나|언니|오빠|선배|후배|엄마|아빠|부모|친척|룸메|지인|아들|딸이")
_HYPO_AFTER = re.compile(r"^\s*" + _NUM + r"(?:이|가)?\s*(?:되면|라면|이라면|이면|될|되고\s*싶)")
_EXPLICIT_GENERIC = re.compile(r"^\s*(?:이라는|라는|이란|란|이라고|라고|가\s*들어간|이\s*들어간|만(?![가-힣]))")
_QUOTES = "'\"‘’“”「」『』"


# 사용자 조건(프로필) 칸으로 나타낼 수 있는 본인 자격 낱말: 판정은 저장된 조건으로 하므로 따로 안내하지 않는다
_PROFILE_TERM = re.compile(r"학과|학부|전공|학년|재학|휴학|졸업|대학원|토익|토플|toeic|toefl|ielts|아이엘츠|opic|오픽|teps|텝스|"
                           r"평점|학점|^\d+(?:\.\d+)?(?:점|학년)?$", re.IGNORECASE)


# 사용자 발화에서 본인 자격 낱말을 찾는 후보 규칙(최종 판단은 _classify가 'self'일 때만). 너무 넓은 말은 뺀다.
_SELF_CAND = re.compile(r"(?<![가-힣A-Za-z0-9])([가-힣A-Za-z0-9]{2,}?)"
                        r"(?=이라서|라서|인데|이고|이며|이에요|예요|이예요|입니다|이야(?!기)|이거든|이니까|이면서)")
_TOO_BROAD_SELF = frozenset({"학생", "대학생", "학부생", "사람", "저는", "제가"})
_HEAD_NOUNS = frozenset({"출신", "가정", "가구", "계층"})


def self_terms(text: str) -> list[str]:
    """발화에서 사용자가 자기 자신에 대해 말한 자격 낱말('저는 저소득층인데' → 저소득층).
    같은 발화에서 '대상·만·필요' 등 필수로도 말했거나 부정·가정·다른 사람 이야기면 넣지 않는다(_classify 기준)."""
    out: list[str] = []
    for m in _SELF_CAND.finditer(text or ""):
        term = m.group(1)
        if term in _HEAD_NOUNS:  # '다문화가정 출신이라서' → 앞 낱말이 자격
            prev = re.findall(r"[가-힣A-Za-z0-9]{2,}", (text or "")[:m.start()])
            if not prev:
                continue
            term = prev[-1]
        if term in GENERIC_TERMS or term in _TOO_BROAD_SELF or term in out:
            continue
        if _classify(text, term) == "self":
            out.append(term)
    return out


def profile_expressible(term: str) -> bool:
    return bool(_PROFILE_TERM.search(term))


@dataclass
class TermIntent:
    required: list[str]
    optional: list[str] = field(default_factory=list)   # 관심 분야(순서만 앞으로)
    relaxed: list[dict[str, str]] = field(default_factory=list)  # {"term", "as": self|interest|generic}


def _occurrences(text: str, term: str) -> list[re.Match]:
    pat = re.escape(term)
    if re.fullmatch(r"[a-z0-9]+", term):
        pat = rf"(?<![a-z]){pat}(?![a-z])"
    return list(re.finditer(pat, text, flags=re.IGNORECASE))


def _clause_before(text: str, start: int) -> str:
    before = text[max(0, start - 20):start]
    return re.split(r"[.!?\n]", before)[-1]


def _classify(text: str, term: str) -> str:
    """'target'·'self'·'interest'·'none' 중 하나. 여러 번 나오면 필수 표현을 먼저 본다."""
    kinds = set()
    for m in _occurrences(text, term):
        after = text[m.end():m.end() + 20]
        before = _clause_before(text, m.start())
        if _TARGET_AFTER.match(after):
            kinds.add("target")
        elif _NEG_AFTER.match(after) or _HYPO_AFTER.match(after) or _OTHER_BEFORE.search(before):
            kinds.add("none")
        elif _INTEREST_AFTER.match(after):
            kinds.add("interest")
        elif _SELF_AFTER.match(after):
            kinds.add("self")
        else:
            kinds.add("none")
    if "target" in kinds:
        return "target"
    if "none" in kinds:  # 같은 발화에 근거 없는 쓰임이 섞이면 지금처럼 필수
        return "none"
    if "interest" in kinds:
        return "interest"
    return "self" if "self" in kinds else "none"


def _explicit_generic(text: str, term: str) -> bool:
    for m in _occurrences(text, term):
        before, after = text[max(0, m.start() - 1):m.start()], text[m.end():m.end() + 12]
        if (before and before in _QUOTES) or _EXPLICIT_GENERIC.match(after):
            return True
    return False


def _latest_with(user_texts: list[str], term: str) -> str | None:
    for t in reversed(user_texts):
        if _occurrences(t, term):
            return t
    return None


def classify_terms(terms: list[str], user_texts: list[str]) -> TermIntent:
    out = TermIntent(required=[])
    for term in terms:
        text = _latest_with(user_texts, term)
        if term in GENERIC_TERMS:
            if text is not None and _explicit_generic(text, term):
                out.required.append(term)
            else:
                out.relaxed.append({"term": term, "as": "generic"})
            continue
        kind = _classify(text, term) if text is not None else "none"
        if kind == "self":
            out.relaxed.append({"term": term, "as": "self"})
        elif kind == "interest":
            out.relaxed.append({"term": term, "as": "interest"})
            out.optional.append(term)
        else:
            out.required.append(term)
    return out
