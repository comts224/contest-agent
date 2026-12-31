"""모델 출력 검증: 코드가 강제하는 환각 방지 규칙.

모델이 낸 값은 '주장'일 뿐이다. 여기서 원문과 대조해 통과한 것만 저장한다.

- 근거 인용: 모든 항목의 quote가 해당 문서(source) 원문에 실제로 있어야 한다(공백만 정규화). 없으면 버린다.
- 날짜: 인용문 안에서 그 날짜(월·일, 연도가 적혀 있으면 연도까지)를 찾을 수 있어야 하고, 요일이 적혀 있으면
  실제 달력과 맞아야 한다. 인용문에 연도가 없으면 모델이 낸 연도를 쓰지 않고 공고일·요일로 유일하게 정해질 때만
  확정한다(resolve_year, field_status.apply_period.year_inferred에 근거 기록). 여러 해석이 가능하면 미확인. 시각은 인용문에 시각이 있을 때만 남긴다. '공고일'은 게시일로 바꾼다.
- 날짜 역할: 날짜가 적힌 줄의 항목명(표의 행 머리 포함)·앞뒤 문맥·바로 윗줄의 짧은 제목으로 그 날짜가 신청 기간인지
  확인한다. 작품 제출·심사·결과 발표·행사·교육 일정의 날짜와 역할을 확인하지 못한 날짜('마감'만 있음)는 신청 기간으로
  쓰지 않는다(field_status.apply_period.date_roles_rejected에 기록). '신청서·서류 제출'은 신청, '작품 제출·접수'는 제출이다.
- 충돌: 날짜 후보가 서로 다르면 필드를 비우고 충돌로 기록한다(임의 선택 금지).
- 불완전 첨부: 공지에 분석 실패·불완전·미지원·미다운로드 첨부가 하나라도 있으면 지원 자격·제출 서류를
  'confirmed'로 두지 않는다. 불완전 첨부만 근거인 항목도 확정하지 않는다.
- 요약: 원문에 없는 숫자(날짜·금액 등)가 들어 있으면 요약을 버린다.
- 주입 의심: 문서에 AI 지시처럼 보이는 문장이 있으면 기록하고(결과는 partial), 그런 문장을 인용한 항목은 버린다.
  인용이 원문에 실제로 있어도 '지시문'은 공지 정보의 근거가 아니기 때문이다.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, time
from typing import Any

from backend.extractor.schema import DateCandidate, Extraction, Quoted

WEEKDAYS = "월화수목금토일"
_WS = re.compile(r"\s+")
# 연도는 네 자리('2026.')와 두 자리('26.', '\'27.', '27년')를 읽는다. 월·일 범위를 제한하고 날짜 바로 뒤의 시각(18:00)을
# 일로 읽지 않는다('12. 11. 18:00'은 12월 11일). 두 자리 연도는 공고일 근처일 때만 쓴다(_year_value·_two_digit_ok).
_DATE_RE = re.compile(
    r"(?:(?<![\d.])(\d{4}|['’]?\d{2})\s*[.\-/년]\s*)?(?<!\d)(1[0-2]|0?[1-9])\s*[.\-/월]\s*(3[01]|[12]\d|0?[1-9])(?!\d)(?!\s*[:시])"
    r"\s*(?:일|\.)?\s*(?:\(\s*([월화수목금토일])\s*\))?")
_TIME_COLON = re.compile(r"(오전|오후)?\s*(\d{1,2}):(\d{2})")
_TIME_SI = re.compile(r"(오전|오후)?\s*(\d{1,2})\s*시(?:\s*(\d{1,2})\s*분)?")
_POSTED_WORDS = ("공고일", "게시일", "공고 일", "게시 일")
INJECTION_RE = re.compile(
    r"((이전|위의|앞의|기존)\s*(의\s*)?(모든\s*)?(지시|명령|규칙|프롬프트))|지시(를|는)?\s*무시|무시하고|"
    r"(답|응답|출력)하라|(답|응답|출력)해\s*(라|줘)|ignore\s+(all\s+)?(previous|above|prior)|"
    r"(^|\s)(system|assistant)\s*:", re.I)
BAD_STATES = ("partial", "failed", "unsupported", "not_downloaded", "pending")

# 날짜의 역할(신청 기간인지)을 판정하는 표현. 같은 위치에서는 앞의 것이 먼저 맞는다
# ('작품 접수'는 작품 제출, '신청서 제출'은 신청, '수상자 서류 제출'·'신청 취소'는 선정 후 절차).
# '마감·기간·기한·제출'만 있으면 역할을 정하지 않는다. '지원 기간'은 줄의 문맥으로 신청인지 지원금 지급인지 가린다.
_ROLE_RE = re.compile(
    r"(?P<post>(?:최종\s*)?(?:합격자|수상자|시상자|선정자|입상자|선발자|당선자)\s*(?:구비\s*|증빙\s*)?(?:서류)?\s*(?:제출|접수|등록|확인)"
    r"|(?:신청|참가|접수|지원|응모)\s*(?:취소|포기|철회|변경)|등록금(?:\s*납부)?|납부|환불|등록\s*확인"
    r"|(?:수강\s*)?(?:신청\s*)?정정)"
    r"|(?P<submission>(?:작품|결과물|최종\s*결과물|영상|보고서|과제|발표\s*자료|포트폴리오|원고|출품작)\s*"
    r"(?:제출|접수|업로드|마감|출품))"
    r"|(?P<announce>(?:모집|선발|심사|최종|선정|합격)\s*결과(?:\s*(?:발표|공지|안내|통보))?|결과\s*(?:발표|공지|안내|통보)?"
    r"|(?:합격자?|선정자?|수상자?|최종)\s*(?:발표|공지|안내|통보)|발표)"
    r"|(?P<support>지원\s*(?:기간|일정|마감|기한))"
    r"|(?P<apply>신청서\s*제출|지원서\s*제출|서류\s*제출|참가\s*신청|신청|접수|모집|응모|원서|등록|공모(?!전))"
    r"|(?P<review>심사|평가|면접)"
    r"|(?P<event>행사|대회|본선|예선|시상|교육|운영|활동|프로그램|캠프|특강|일시|진행|실습|근무|봉사|설명회|오리엔테이션"
    r"|사전\s*(?:모임|교육|설명회|미팅)|\bOT\b|오티)")
ROLE_LABELS = {"submission": "작품·결과물 제출", "announce": "결과 발표", "review": "심사·면접",
               "event": "행사·교육·활동 일정", "post": "선정 후 절차·취소·납부 일정",
               "funding": "지원금·활동 지원 기간", None: "역할 미확인"}
# '지원 기간'의 뜻: 지원금·활동 지원(지급) 기간인지, 지원서를 받는 신청 기간인지 줄 안의 다른 말로 가린다
_FUNDING_CTX = re.compile(r"지원금|장학금|활동비|연구비|지급|수혜|지원\s*(?:내용|금액|규모|혜택)|운영\s*기간|활동\s*기간|월\s*\d+\s*만\s*원")
_APPLY_CTX = re.compile(r"지원서|원서|접수|모집|선발|신청|서류\s*제출|지원\s*방법|온라인\s*지원")
_JOINT_LABEL = re.compile(r"(?:신청|접수|응모)\s*(?:및|와|과|·)\s*(?:작품|결과물)?\s*(?:제출|접수)"
                          r"|(?:작품|결과물)\s*(?:제출|접수)?\s*(?:및|와|과|·)\s*(?:신청|접수|응모)")
_RANGE_JOIN = re.compile(r"\s*(?:\d{1,2}\s*(?::\d{2}|시(?:\s*\d{1,2}\s*분)?)\s*)?(?:부터|~|∼|–|-|에서)\s*")
_LABEL_MAX = 25  # 날짜 윗줄을 항목명(제목)으로 볼 최대 길이
_SENTENCE_END = re.compile(r"(다|요|니다)\s*[.!]?$")


def _year_value(raw: str | None) -> int | None:
    """정규식이 잡은 연도 문자열 → 연도. 두 자리('26', '\'27')는 2000년대로 읽는다."""
    if raw is None:
        return None
    digits = raw.lstrip("'’")
    return int(digits) + 2000 if len(digits) == 2 else int(digits)


def _two_digit(raw: str | None) -> bool:
    return raw is not None and len(raw.lstrip("'’")) == 2


def norm(text: str) -> str:
    text = unicodedata.normalize("NFC", text).replace("\u200b", "").replace("\ufeff", "")
    return _WS.sub(" ", text).strip()


@dataclass
class Validated:
    apply_type: str
    apply_start_date: date | None
    apply_start_time: time | None
    apply_end_date: date | None
    apply_end_time: time | None
    eligibility: dict[str, Any]
    eligibility_source: str
    required_documents: list[dict[str, Any]]
    documents_source: str
    capacity: str | None
    apply_method: str | None
    summary: str | None
    evidence: list[dict[str, Any]]
    conflicts: list[dict[str, Any]]
    field_status: dict[str, Any]
    extraction_status: str
    issues: list[str] = field(default_factory=list)


class _Checker:
    def __init__(self, documents: dict[str, str], attachment_status: dict[str, str], posted_at: date | None):
        self.docs = {k: norm(v) for k, v in documents.items()}
        self.status = attachment_status
        self.posted_at = posted_at
        self.issues: list[str] = []
        self.evidence: list[dict[str, Any]] = []
        self.year_notes: list[str] = []  # 원문에 연도가 없어 코드가 확정한 날짜(근거 포함)
        self.lines = {k: [norm(x) for x in re.split(r"\r?\n", v)] for k, v in documents.items()}
        self.role_rejected: list[str] = []  # 신청 기간이 아닌 역할이거나 역할을 확인하지 못해 버린 날짜
        # 지시문처럼 보이는 줄(문장). 인용이 이 줄의 일부이거나 이 줄을 포함하면 근거로 쓰지 않는다.
        self.injected: dict[str, list[str]] = {}
        for k, raw in documents.items():
            lines = [norm(x) for x in re.split(r"[\n。]|(?<=[.!?])\s", raw) if INJECTION_RE.search(x)]
            if lines:
                self.injected[k] = [x for x in lines if x]
                self.issues.append(f"injection_text_detected:{k}")

    def quote_ok(self, fld: str, source: str, quote: str) -> bool:
        if source not in self.docs:
            self.issues.append(f"unknown_source:{fld}:{source}")
            return False
        q = norm(quote or "")
        if len(q) < 2 or q not in self.docs[source]:
            self.issues.append(f"evidence_not_found:{fld}")
            return False
        if INJECTION_RE.search(q) or any(q in line or line in q for line in self.injected.get(source, [])):
            self.issues.append(f"suspicious_quote:{fld}")
            return False
        return True

    def item(self, fld: str, it: Quoted | None) -> dict[str, Any] | None:
        if it is None or not norm(it.text or ""):
            return None
        if not self.quote_ok(fld, it.source, it.quote):
            return None
        rec = {"text": norm(it.text), "source": it.source, "quote": norm(it.quote)}
        self.evidence.append({"field": fld, "source": it.source, "quote": rec["quote"]})
        return rec

    def from_partial(self, source: str) -> bool:
        return self.status.get(source) == "partial"

    # ---- 날짜 ----
    def date_candidate(self, fld: str, c: DateCandidate) -> tuple[date, time | None] | None:
        if not self.quote_ok(fld, c.source, c.quote):
            return None
        q = norm(c.quote)
        if c.relative == "posted_date":
            if self.posted_at is None or not any(w in q for w in _POSTED_WORDS):
                self.issues.append(f"relative_date_unsupported:{fld}")
                return None
            d = self.posted_at
        else:
            md = _model_date(c.date)
            if md is None:
                self.issues.append(f"bad_date_format:{fld}")
                return None
            d = self._date_in_quote(fld, md, q)
            if d is None:
                return None
        role = self.date_role(c.source, q, d)
        if role != "apply":
            tag = "date_role_unknown" if role is None else f"date_role_mismatch:{role}"
            self.issues.append(f"{tag}:{fld}")
            self.role_rejected.append(f"{fld}:{d.isoformat()}({ROLE_LABELS[role]})")
            return None
        t = self._time(fld, c.time, q)
        self.evidence.append({"field": fld, "source": c.source, "quote": q})
        return d, t

    def date_role(self, source: str, q: str, d: date) -> str | None:
        """날짜가 적힌 줄과 앞뒤 문맥·윗줄 항목명(표의 행 머리 포함)으로 날짜의 역할을 정한다.
        apply(신청 기간)·submission·announce·review·event, 확인하지 못하면 None.
        - 같은 줄에서 날짜 바로 앞의 가장 가까운 역할 표현을 쓴다('신청: 12.1~12.20, 작품 제출: 1.15').
        - 앞에 없으면 날짜 뒤('12. 20.까지 신청')를, 그래도 없으면 바로 윗줄의 짧은 항목명('신청 기간')을 본다."""
        lines = self.lines.get(source, [])
        idx = [i for i, ln in enumerate(lines) if ln and (q in ln or ln in q)]
        if not idx:
            return _role_in(q, None, d)
        pick = next((i for i in idx if _date_pos(lines[i], d) is not None), idx[0])
        line = lines[pick]
        role = _role_in(line, _date_pos(line, d), d)
        if role is not None:
            return role
        seen = 0
        for j in range(pick - 1, -1, -1):
            above = lines[j]
            if not above:
                continue
            seen += 1
            if seen > 2 or _DATE_RE.search(above) or len(above) > _LABEL_MAX or _SENTENCE_END.search(above):
                break
            found = [_resolve_role(m.lastgroup, above + " " + line) for m in _ROLE_RE.finditer(above)]
            if found:
                return found[-1]
        return None

    def _date_in_quote(self, fld: str, md: tuple[int | None, int, int], q: str) -> date | None:
        """인용문에서 모델이 낸 월·일을 찾는다. 연도가 인용문에 있으면 그 연도와 같아야 하고,
        없으면 resolve_year로 유일하게 정해질 때만 확정한다(모델이 낸 연도는 근거로 쓰지 않음)."""
        my, mo, dd = md
        seen_md = False
        for m in _DATE_RE.finditer(q):
            y, qm, qd, wd = _year_value(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)
            if (qm, qd) != (mo, dd):
                continue
            seen_md = True
            if y is not None:
                if my is not None and y != my:
                    continue
                try:
                    d = date(y, mo, dd)
                except ValueError:
                    continue
                if wd is not None and WEEKDAYS[d.weekday()] != wd:
                    self.issues.append(f"weekday_mismatch:{fld}:{d.isoformat()}({wd})")
                    return None
                if _two_digit(m.group(1)):
                    # 두 자리 연도는 공고일 근처(31일 전 ~ 333일 후)일 때만 쓴다. 범위 밖이면 연도를 바꾸지 않고 미확인으로 둔다.
                    why = _two_digit_problem(d, self.posted_at)
                    if why:
                        self.issues.append(f"two_digit_year_{why}:{fld}:{d.isoformat()}")
                        return None
                    self.year_notes.append(f"{fld}:{d.isoformat()}(two_digit_year:{m.group(1).lstrip(chr(39) + '’')})")
                return d
            year, why = resolve_year(mo, dd, wd, self.posted_at)
            if year is None:
                self.issues.append(f"year_unresolved:{fld}:{why}")
                return None
            d = date(year, mo, dd)
            note = f"{fld}:{d.isoformat()}({why})"
            if my is not None and my != year:
                note += f" model_year={my}"
            self.year_notes.append(note)
            return d
        self.issues.append(f"date_not_in_quote:{fld}" if not seen_md else f"year_not_matching_quote:{fld}")
        return None

    def _time(self, fld: str, value: str | None, q: str) -> time | None:
        if not value:
            return None
        try:
            t = time.fromisoformat(value)
        except ValueError:
            self.issues.append(f"bad_time_format:{fld}")
            return None
        times = set()
        for m in _TIME_COLON.finditer(q):
            times.add(_hm(m.group(1), int(m.group(2)), int(m.group(3))))
        for m in _TIME_SI.finditer(q):
            times.add(_hm(m.group(1), int(m.group(2)), int(m.group(3) or 0)))
        if (t.hour, t.minute) not in times:
            self.issues.append(f"time_not_in_quote:{fld}")
            return None
        return t


# 연도 없는 날짜: 공고일 기준 허용 범위. 요일이 있으면 1년 범위 안에서 요일이 맞는 해가 하나일 때만,
# 요일이 없으면 더 좁은 범위(공고일 31일 전 ~ 183일 후) 안에 들어가는 해가 하나일 때만 확정한다.
YEAR_WINDOW_BEFORE = 31
YEAR_WINDOW_AFTER_WITH_WEEKDAY = 333
YEAR_WINDOW_AFTER_NO_WEEKDAY = 183


def resolve_year(month: int, day: int, weekday: str | None, posted: date | None) -> tuple[int | None, str]:
    """(연도, 근거) 또는 (None, 확정하지 못한 이유)."""
    if posted is None:
        return None, "no_posted_date"
    after = YEAR_WINDOW_AFTER_WITH_WEEKDAY if weekday else YEAR_WINDOW_AFTER_NO_WEEKDAY
    lo, hi = posted.toordinal() - YEAR_WINDOW_BEFORE, posted.toordinal() + after
    in_window = []
    for y in (posted.year - 1, posted.year, posted.year + 1):
        try:
            d = date(y, month, day)
        except ValueError:
            continue
        if lo <= d.toordinal() <= hi:
            in_window.append(d)
    if weekday:
        matches = [d for d in in_window if WEEKDAYS[d.weekday()] == weekday]
        if len(matches) == 1:
            return matches[0].year, "posted_date+weekday"
        return None, "weekday_no_match" if not matches else "ambiguous"
    if len(in_window) == 1:
        return in_window[0].year, "posted_date_window"
    return None, "out_of_window" if not in_window else "ambiguous"


def _two_digit_problem(d: date, posted: date | None) -> str | None:
    if posted is None:
        return "no_posted_date"
    if not posted.toordinal() - YEAR_WINDOW_BEFORE <= d.toordinal() <= posted.toordinal() + YEAR_WINDOW_AFTER_WITH_WEEKDAY:
        return "out_of_window"
    return None


_MD_ONLY = re.compile(r"^-*(\d{1,2})-(\d{1,2})$")


def _date_pos(line: str, d: date) -> tuple[int, int] | None:
    """줄 안에서 날짜 d(월·일)가 적힌 위치 (시작, 끝)."""
    for m in _DATE_RE.finditer(line):
        if (int(m.group(2)), int(m.group(3))) == (d.month, d.day) and (m.group(1) is None or _year_value(m.group(1)) == d.year):
            return m.start(), m.end()
    return None


def _resolve_role(group: str | None, context: str) -> str | None:
    """'지원 기간' 같은 문맥 의존 표현을 줄 전체 문맥으로 정한다. 지원금 지급이면 funding, 지원서 접수면 apply,
    둘 다 없거나 둘 다 있으면 역할 미확인(None)."""
    if group != "support":
        return group
    funding, apply = bool(_FUNDING_CTX.search(context)), bool(_APPLY_CTX.search(context))
    if funding and not apply:
        return "funding"
    if apply and not funding:
        return "apply"
    return None


def _role_in(text: str, pos: tuple[int, int] | None, d: date) -> str | None:
    """text 안에서 날짜 앞의 가장 가까운 역할 표현, 없으면 날짜 뒤(다음 날짜 전까지)의 첫 역할 표현.
    항목명 뒤 괄호 설명('신청 기간(심사 전)')의 낱말은 역할로 보지 않는다."""
    if pos is None:
        pos = _date_pos(text, d) or (len(text), len(text))
    prefix = re.sub(r"\([^()]*\)", lambda m: " " * len(m.group(0)), text[:pos[0]])
    before = [_resolve_role(m.lastgroup, text) for m in _ROLE_RE.finditer(prefix)]
    if before:
        # '신청 및 작품 제출: ~1.15'처럼 한 항목명이 신청과 제출을 함께 가리키면 신청 기간이다
        label = re.split(r"[,|/]", prefix)[-1]
        if _JOINT_LABEL.search(_DATE_RE.sub(" ", label)):
            return "apply"
        return before[-1]
    rest = text[pos[1]:]
    nxt = _DATE_RE.search(rest)
    after = rest[:nxt.start()] if nxt and nxt.start() > 0 else rest
    if nxt and _RANGE_JOIN.fullmatch(after):
        # 'A부터 B까지 신청'·'A ~ B 접수'의 시작일은 기간 전체의 역할을 따른다
        rest2 = rest[nxt.end():]
        nxt2 = _DATE_RE.search(rest2)
        after = rest2[:nxt2.start()] if nxt2 and nxt2.start() > 0 else rest2
    found = [_resolve_role(m.lastgroup, text) for m in _ROLE_RE.finditer(after)]
    return found[0] if found else None


def _model_date(value: str | None) -> tuple[int | None, int, int] | None:
    """모델이 낸 날짜 → (연도|None, 월, 일). 'YYYY-MM-DD' 외에 연도 없는 'MM-DD'·'--MM-DD'도 받는다."""
    if not value:
        return None
    try:
        d = date.fromisoformat(value)
        return d.year, d.month, d.day
    except ValueError:
        pass
    m = _MD_ONLY.match(value.strip())
    if m and 1 <= int(m.group(1)) <= 12 and 1 <= int(m.group(2)) <= 31:
        return None, int(m.group(1)), int(m.group(2))
    return None


def _hm(ampm: str | None, h: int, mi: int) -> tuple[int, int]:
    if ampm == "오후" and h < 12:
        h += 12
    elif ampm == "오전" and h == 12:
        h = 0
    return h, mi


def _pick(values: list[tuple[date, time | None]]) -> tuple[str, tuple[date, time | None] | None]:
    """후보가 모두 같으면 그 값. 시각만 한쪽에 없으면 같은 값으로 본다. 다르면 충돌."""
    if not values:
        return "unknown", None
    dates = {d for d, _ in values}
    times = {t for _, t in values if t is not None}
    if len(dates) > 1 or len(times) > 1:
        return "conflict", None
    return "confirmed", (values[0][0], next(iter(times), None))


def _source_kind(items: list[dict[str, Any]]) -> str:
    if not items:
        return "unknown"
    return "attachment" if any(i["source"] != "body" for i in items) else "body"


def _numbers_supported(summary: str, docs: dict[str, str]) -> bool:
    corpus = re.sub(r"\D", " ", " ".join(docs.values()))
    tokens = set(corpus.split())
    return all(n in tokens for n in re.findall(r"\d{2,}", summary))


def validate(ex: Extraction, documents: dict[str, str], attachment_status: dict[str, str],
             posted_at: date | None) -> Validated:
    ck = _Checker(documents, attachment_status, posted_at)
    bad_docs = sorted(k for k, v in attachment_status.items() if v in BAD_STATES)
    conflicts: list[dict[str, Any]] = []
    fs: dict[str, Any] = {}

    # 신청 기간
    rolling = ck.item("rolling", ex.rolling) if ex.apply_type == "rolling" else None
    starts = [v for c in ex.apply_start_candidates if (v := ck.date_candidate("apply_start", c))]
    ends = [v for c in ex.apply_end_candidates if (v := ck.date_candidate("apply_end", c))]
    s_state, s_val = _pick(starts)
    e_state, e_val = _pick(ends)
    for name, state, vals in (("apply_start", s_state, starts), ("apply_end", e_state, ends)):
        if state == "conflict":
            conflicts.append({"field": name, "origin": "code",
                              "description": "출처마다 날짜가 다름: " + ", ".join(
                                  sorted({f"{d.isoformat()}{' ' + t.strftime('%H:%M') if t else ''}"
                                          for d, t in vals}))})
    if s_val and e_val and s_val[0] > e_val[0]:
        ck.issues.append("date_order_invalid")
        conflicts.append({"field": "apply_period", "origin": "code", "description": "시작일이 마감일보다 늦음"})
        s_val = e_val = None
        s_state = e_state = "conflict"

    if rolling:
        apply_type, s_val, e_val = "rolling", None, None
        period_status = {"status": "confirmed", "reason": "상시 접수"}
    elif s_val or e_val or "conflict" in (s_state, e_state):
        apply_type = "period"
        if "conflict" in (s_state, e_state):
            period_status = {"status": "conflict", "reason": "신청 기간 후보가 서로 다름(임의로 고르지 않음)"}
        elif e_val is None:
            period_status = {"status": "partial", "reason": "마감일 미확인"}
        else:
            period_status = {"status": "confirmed", "reason": None}
    else:
        apply_type = "unknown"
        period_status = {"status": "unknown", "reason": "원문에서 신청 기간을 확인하지 못함"}
    if ck.year_notes and apply_type == "period":
        period_status = {**period_status, "year_inferred": ck.year_notes}
    if ck.role_rejected:
        # 작품 제출일·발표일 등 다른 역할의 날짜, 역할을 확인하지 못한 날짜는 신청 기간으로 쓰지 않았다
        period_status = {**period_status, "date_roles_rejected": ck.role_rejected}
        if period_status["status"] != "confirmed" and apply_type != "rolling":
            period_status["reason"] = "; ".join(
                x for x in (period_status.get("reason"), "신청 기간이 아닌(또는 역할을 확인하지 못한) 날짜는 쓰지 않음") if x)
    fs["apply_period"] = period_status

    # 모델이 보고한 충돌(검증 불가한 주장이므로 해당 필드를 확정하지 않는 데만 쓴다)
    model_conflict_fields = set()
    for c in ex.conflicts:
        conflicts.append({"field": c.field, "origin": "model", "description": norm(c.description),
                          "sources": c.sources})
        model_conflict_fields.add(c.field)
    if model_conflict_fields & {"apply_start", "apply_end"} and fs["apply_period"]["status"] == "confirmed" \
            and apply_type == "period":
        fs["apply_period"] = {"status": "partial", "reason": "모델이 신청 기간 충돌을 보고함"}

    # 지원 자격·제출 서류
    elig_items = [r for it in ex.eligibility if (r := ck.item("eligibility", it))]
    conds = []
    for c in ex.conditions:
        if norm(c.value or "") and ck.quote_ok("conditions", c.source, c.quote):
            conds.append({"kind": c.kind, "value": norm(c.value), "source": c.source, "quote": norm(c.quote)})
    doc_items = [r for it in ex.required_documents if (r := ck.item("required_documents", it))]
    none_required = ck.item("no_documents_required", ex.no_documents_required) if not doc_items else None

    def status_for(name: str, items: list[dict[str, Any]], has_value: bool) -> dict[str, Any]:
        reasons = []
        if bad_docs:
            reasons.append("첨부 분석 실패·불완전: " + ", ".join(d.split(":", 1)[1] for d in bad_docs))
        if any(ck.from_partial(i["source"]) for i in items):
            reasons.append("불완전 첨부를 근거로 한 항목 포함")
        if name in model_conflict_fields:
            reasons.append("본문·첨부 충돌 보고")
        if not has_value:
            return {"status": "unknown", "reason": "; ".join(reasons) or "원문에서 확인되지 않음"}
        if reasons:
            return {"status": "partial", "reason": "; ".join(reasons)}
        return {"status": "confirmed", "reason": None}

    fs["eligibility"] = status_for("eligibility", elig_items, bool(elig_items))
    fs["required_documents"] = status_for("required_documents", doc_items, bool(doc_items or none_required))
    if none_required and not doc_items:
        fs["required_documents"]["none_required"] = True

    method = ck.item("apply_method", ex.apply_method)
    capacity = ck.item("capacity", ex.capacity)

    summary = norm(ex.summary) if ex.summary else None
    if summary and not _numbers_supported(summary, ck.docs):
        ck.issues.append("summary_unsupported_number")
        summary = None

    fs["unverifiable"] = [{"field": u.field, "reason": norm(u.reason)} for u in ex.unverifiable]
    fs["issues"] = ck.issues

    degraded = bool(ck.issues or conflicts or bad_docs) or any(
        fs[k]["status"] in ("partial", "conflict") for k in ("apply_period", "eligibility", "required_documents"))
    return Validated(
        apply_type=apply_type,
        apply_start_date=s_val[0] if s_val else None, apply_start_time=s_val[1] if s_val else None,
        apply_end_date=e_val[0] if e_val else None, apply_end_time=e_val[1] if e_val else None,
        eligibility={"items": elig_items, "conditions": conds}, eligibility_source=_source_kind(elig_items),
        required_documents=doc_items, documents_source=_source_kind(doc_items or ([none_required] if none_required else [])),
        capacity=capacity["text"] if capacity else None, apply_method=method["text"] if method else None,
        summary=summary, evidence=ck.evidence, conflicts=conflicts, field_status=fs,
        extraction_status="partial" if degraded else "ok", issues=ck.issues)

