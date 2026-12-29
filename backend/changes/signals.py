"""공지 텍스트 신호 판별(순수 함수, DB·LLM 없음).

- cancellation: 원문에 '모집 취소'가 확인 가능한 형태로 적혀 있는지. 확실한 표현만 인정한다.
  '중복 신청 시 신청을 취소합니다'처럼 조건부·신청자 취소 안내는 취소로 보지 않는다.
- norm_text: 문장 비교용 정규화(공백·문장부호 차이 무시).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# 모집·행사 자체가 취소됐음을 밝히는 문장. (주어 + 취소 + 완료·안내형 어미)
_SUBJECT = r"(?:모집|접수|신청|행사|교육|프로그램|공모|공모전|선발|대회|경진대회|캠프|특강|설명회|강좌|과정|사업|본\s*공고|공고)"
_CANCEL_SENTENCE = re.compile(
    rf"{_SUBJECT}\s*(?:이|가|은|는|을|를)?\s*(?:전면\s*|부득이하게\s*|부득이\s*)?"
    r"취소\s*(?:되었습니다|되었음|되었다|되었으며|되어|됨|됩니다|합니다|하였습니다|함)")
_CANCEL_TITLE = re.compile(r"^\s*[\[\(（【]\s*(?:모집\s*)?취소\s*[\]\)）】]")
# 조건부·신청자 측 취소 안내(취소 사실이 아님)
_NOT_FACT = re.compile(r"경우|시\s|시에는|할\s*수|가능|불이익|위약|환불|원하는|희망|요청|본인이|하려면|방법|절차|기한|까지")


@dataclass(frozen=True)
class Cancellation:
    cancelled: bool
    quote: str | None = None


def detect_cancellation(title: str, body_text: str) -> Cancellation:
    """제목 앞의 [취소] 표시 또는 본문의 '모집이 취소되었습니다'류 문장이 있으면 취소로 본다."""
    if _CANCEL_TITLE.search(title or ""):
        return Cancellation(True, title.strip()[:120])
    for line in re.split(r"[\n\r]+|(?<=[.!?。])\s+", body_text or ""):
        line = line.strip()
        if not line or _NOT_FACT.search(line):
            continue
        if _CANCEL_SENTENCE.search(line):
            return Cancellation(True, line[:120])
    return Cancellation(False, None)


_PUNCT = re.compile(r"[\s\-–—·•,.:;!?()\[\]{}「」『』<>\"'‘’“”/]+")


def norm_text(s: str | None) -> str:
    return _PUNCT.sub("", s or "").casefold()


def numbers_in(s: str | None) -> list[int]:
    return sorted({int(x) for x in re.findall(r"\d+", (s or "").replace(",", ""))})
