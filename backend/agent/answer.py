"""최종 답변 구성과 근거 검증.

- 기간·제출 서류·지원 판정·원문 링크는 코드가 DB(도구와 같은 조회)로 카드에 채운다. LLM 문장은 이를 바꾸지 못한다.
- 도구 결과에 나오지 않은 공지는 추천에서 뺀다.
- LLM 문장에서 지원 가능·불가를 단정하는 문장은 지운다(판정은 규칙 엔진 결과만 카드에 표시).
- LLM 문장의 숫자·날짜가 도구 결과·사용자 메시지에 없으면 그 문장을 지운다. 이 검사는 보조 수단일 뿐이며,
  사실 정보는 처음부터 LLM 문장이 아니라 카드로 전달한다.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from backend.agent.tools import NoticeView, ToolContext, analysis_state, judge, notice_detail

FIELD_NAMES = {"eligibility": "지원 자격", "required_documents": "제출 서류", "apply_period": "신청 기간",
               "apply_start": "신청 시작일", "apply_end": "신청 마감일", "apply_method": "신청 방법", "capacity": "모집 인원"}
TEAM_LABELS = {"none": "팀 구성 필수 아님", "confirmed": "팀 구성 요건 충족",
               "unconfirmed": "팀 구성 요건 미확인(신청 전 확인 필요)"}
VERDICT_LABELS = {"eligible": "지원 가능", "ineligible": "지원 불가", "unknown": "판단 불가"}

_V = r"(?:지원|신청|참가|참여|응모|접수)"
_ELIG_CLAIM = re.compile(
    rf"{_V}\s*(?:이|은|는)?\s*(?:가능|불가|어렵|힘들)|{_V}\s*(?:하실|할|하셔도|해도)\s*(?:수\s*(?:있|없)|됩|돼|되)|"
    rf"{_V}\s*(?:대상|자격)\s*(?:이|에|입|이에|이세|이십|이\s*아니|에\s*해당|이\s*됩|이\s*돼)|"
    r"자격(?:을|이|은|도)?\s*(?:충족|만족|갖추|갖춘|갖추셨|되|돼|안\s*되|없|있|충분|부족|미달|맞)|"
    r"(?:요건|조건)(?:을|이|은|에|도)?\s*(?:모두\s*)?(?:충족|만족|갖추|갖춘|되|돼|맞|부합|해당|미달|안\s*맞)|"
    r"(?:충족|만족)\s*(?:하지\s*못|못\s*하|하십|하셨|합니다|해요|하세요|하시)|"
    r"해당(?:되|돼|하|합|이\s*되|이\s*안|\s*안|되지|하지)|대상(?:이|에)\s*(?:해당|아닙|아니|맞|들어)|대상이(?:에요|예요|세요|십니다|입니다|네요)|"
    r"대상\s*(?:입니다|이에요|이세요|이십니다)")
# 판정 단정이 아닌 표현: '지원 가능 여부', '~할 수 있는지'(질문·확인 요청), '홈페이지에서 신청하실 수 있어요'(신청 방법 안내)
_NOT_CLAIM = re.compile(
    r"(?:지원|신청|참가|참여|응모)?\s*(?:가능|자격)\s*(?:여부|을\s*확인|를\s*확인|은\s*카드|는\s*카드)"
    r"|\S*(?:는지|인지|은지|을지|할지)(?=\s|$|[?.!,])"
    r"|(?:에서|으로|로|통해|통하여)\s+(?:지원|신청|참가|참여|응모|접수)\s*(?:하실|할)\s*수\s*있")


class Recommendation(BaseModel):
    model_config = ConfigDict(extra="ignore")
    notice_id: str = Field(min_length=1, max_length=40)
    reason: str = Field(default="", max_length=400)


class FinalAnswer(BaseModel):
    model_config = ConfigDict(extra="ignore")
    message: str = Field(max_length=2000)
    recommendations: list[Recommendation] = Field(default_factory=list, max_length=10)
    follow_up_questions: list[str] = Field(default_factory=list, max_length=3)


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?。])\s+|\n+", text or "")
    return [p for p in (x.strip() for x in parts) if p]


def _digits(text: str) -> set[str]:
    return {d.lstrip("0") or "0" for d in re.findall(r"\d+", text)}


def sanitize(text: str, corpus_digits: set[str]) -> tuple[str, list[dict[str, str]]]:
    kept, removed = [], []
    for s in _sentences(text):
        if _ELIG_CLAIM.search(_NOT_CLAIM.sub(" ", s)):
            removed.append({"sentence": s, "why": "지원 가능 여부 단정(판정은 규칙 엔진 결과만 표시)"})
            continue
        missing = _digits(s) - corpus_digits
        if missing:
            removed.append({"sentence": s, "why": "도구 결과에 없는 숫자: " + ", ".join(sorted(missing))})
            continue
        kept.append(s)
    return " ".join(kept), removed


_NOTICE_WORDS = r"(?:공모전|경진대회|대회|챌린지|장학금|장학생|프로그램|캠프|특강|아카데미|인턴십|설명회|교육|모집|컨설팅|코칭|탐방)"
_QUOTED_TITLE = re.compile(rf"[「『“\"']([^」』”\"'\n]{{2,60}}?{_NOTICE_WORDS})[」』”\"']")
_MOCK_TITLE = re.compile(rf"\[가상\]\s*([^,.!?\n「」『』“”\"']{{2,60}}?{_NOTICE_WORDS})")


def _core(s: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]", "", re.sub(r"\[가상\]", "", s or "").lower())


def ground_mentions(text: str, titles: dict[str, str], allowed: set[str]) -> tuple[str, list[dict[str, str]]]:
    """답변 문장이 검색·조회 결과에 없는 공지를 언급하면 그 문장을 지운다.
    titles: 전체 공지 {notice_id: 제목}, allowed: 이 세션에서 도구 결과로 나온 notice_id.
    - DB에 있지만 도구 결과에 나오지 않은 공지의 제목을 말하는 문장
    - 공지 제목처럼 쓴 표현(따옴표·[가상] 머리말)이 도구 결과의 어떤 공지와도 맞지 않는 문장(존재하지 않는 공지)"""
    allowed_cores = [_core(t) for k, t in titles.items() if k in allowed]
    other_cores = [c for k, t in titles.items() if k not in allowed and len(c := _core(t)) >= 6]
    kept, removed = [], []
    for s in _sentences(text):
        cs = _core(s)
        if any(c in cs for c in other_cores):
            removed.append({"sentence": s, "why": "검색·조회 결과에 없는 공지를 언급"})
            continue
        named = [_core(m) for m in _QUOTED_TITLE.findall(s) + _MOCK_TITLE.findall(s)]
        if any(n and not any(n in a or a in n for a in allowed_cores) for n in named):
            removed.append({"sentence": s, "why": "도구 결과에 없는 공지명"})
            continue
        kept.append(s)
    return " ".join(kept), removed


# 신청 기간 날짜 대조: 문장이 가리키는 공지(카드)의 신청 시작·마감일과 다른 날짜를 신청 기간처럼 말하면 지운다.
# 숫자 검사는 이번 답변의 도구 결과 전체가 근거라 다른 공지의 날짜 숫자로도 통과하므로, 공지별로 다시 본다.
# 평점(3.5)과 헷갈리지 않게 'M월 D일'·'M/D'만 날짜로 읽는다.
_MD = re.compile(r"(?<!\d)(\d{1,2})\s*월\s*(\d{1,2})\s*일|(?<![\d/.])(\d{1,2})\s*/\s*(\d{1,2})(?![\d/])")
_PERIOD_WORD = re.compile(r"마감|까지|신청|접수|시작|부터|기간|모집|지원\s*(?:서|하|할|가능)")


def _md_dates(s: str) -> list[tuple[int, int]]:
    out = []
    for m in _MD.finditer(s):
        mo, dd = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        out.append((int(mo), int(dd)))
    return out


def _card_period_md(card: dict[str, Any]) -> set[tuple[int, int]]:
    per = card.get("period") or {}
    if card.get("analysis_state") != "fresh":
        return set()
    out = set()
    for k in ("apply_start", "apply_end"):
        if per.get(k):
            y, mo, dd = (int(x) for x in per[k].split("-"))
            out.add((mo, dd))
    return out


def _card_for(sentence: str, cards: list[dict[str, Any]]) -> dict[str, Any] | None:
    """문장이 언급한 카드. 제목이 들어 있는 카드가 하나면 그 카드, 카드가 하나뿐이고 다른 제목이 없으면 그 카드."""
    cs = _core(sentence)
    hits = [c for c in cards if len(core := _core(c.get("title") or "")) >= 4 and core in cs]
    if hits:
        longest = max(len(_core(c["title"])) for c in hits)
        top = [c for c in hits if len(_core(c["title"])) == longest]
        return top[0] if len(top) == 1 else None
    return cards[0] if len(cards) == 1 else None


def ground_dates(text: str, cards: list[dict[str, Any]], own: dict[str, Any] | None = None
                 ) -> tuple[str, list[dict[str, str]]]:
    """own: 카드의 추천 이유처럼 문장이 가리키는 카드가 정해진 경우."""
    kept, removed = [], []
    for s in _sentences(text):
        dates = _md_dates(s)
        card = own if own is not None else _card_for(s, cards)
        if dates and card is not None and _PERIOD_WORD.search(s):
            allowed = _card_period_md(card)
            bad = [f"{m}월 {d}일" for m, d in dates if (m, d) not in allowed]
            if bad:
                why = ("공지 카드의 신청 기간과 다른 날짜: " if allowed else "공지 카드에서 확인되지 않은 신청 기간 날짜: ")
                removed.append({"sentence": s, "why": why + ", ".join(bad)})
                continue
        kept.append(s)
    return " ".join(kept), removed


def build_card(ctx: ToolContext, v: NoticeView, reason: str | None) -> dict[str, Any]:
    d = notice_detail(ctx, v)
    res = judge(v, ctx.profile, ctx.clock, ctx.school_names)
    unknowns: list[dict[str, str]] = []
    if d.get("unavailable"):
        unknowns.append({"field": "전체", "reason": d["unavailable"]})
    else:
        for fld, label in (("eligibility", "지원 자격"), ("required_documents", "제출 서류")):
            st = d[fld]
            if st.get("status") not in ("confirmed", None):
                unknowns.append({"field": label, "reason": st.get("reason") or f"확인 상태: {st.get('status')}"})
        if d.get("period_status") not in ("confirmed", None):
            unknowns.append({"field": "신청 기간", "reason": f"확인 상태: {d['period_status']}"})
        for u in d.get("unverifiable", []):
            unknowns.append({"field": FIELD_NAMES.get(u.get("field", ""), u.get("field", "")),
                             "reason": u.get("reason", "")})
        if not d.get("apply_method"):
            unknowns.append({"field": "신청 방법", "reason": "원문에서 신청 방법을 확인하지 못함"})
    if analysis_state(v) == "stale":
        unknowns.append({"field": "분석 최신 여부",
                         "reason": "원문·첨부가 바뀐 뒤 분석이 갱신되지 않음. 원문 링크로 확인 필요 (" +
                                   ", ".join(v.stale) + ")"})
    if not ctx.profile.provided():
        res.notes.append("사용자 조건이 입력되지 않음")
    elig = res.to_dict()
    elig["verdict_label"] = VERDICT_LABELS[res.verdict]
    # 개인 지원 자격과 팀 구성 요건을 나눠 표시한다(팀 요건은 team_requirements·team_status)
    elig["checks"] = [{k: c[k] for k in ("condition", "result", "reason", "user_value", "source")}
                      for c in elig["checks"] if c["result"] != "info" and c["scope"] == "personal"]
    elig["personal_verdict_label"] = VERDICT_LABELS[res.personal_verdict]
    elig["team_status_label"] = TEAM_LABELS[res.team_status]
    docs = d.get("required_documents") or {}
    return {
        "notice_id": v.key, "title": v.notice.title, "url": v.notice.url, "is_mock": v.is_mock,
        "mock_label": "가상 데이터: 개발·시연용으로 창작한 공지" if v.is_mock else None,
        "category": d["category"], "analysis_state": d["analysis_state"],
        "period": d["period"], "eligibility": elig,
        "required_documents": {"status": docs.get("status"), "none_required": docs.get("none_required", False),
                               "items": _dedupe([x["text"] for x in docs.get("items", [])]),
                               "reason": docs.get("reason")} if docs else None,
        "apply_method": d.get("apply_method"), "capacity": d.get("capacity"),
        "unknowns": unknowns, "reason": reason or None,
    }


def _dedupe(xs: list[str]) -> list[str]:
    seen, out = set(), []
    for x in xs:
        k = re.sub(r"\s+", "", x)
        if k not in seen:
            seen.add(k)
            out.append(x)
    return out
