"""Agent 도구 4개: search_notices · get_notice_detail · check_eligibility · set_user_profile.

- DB는 읽기만 한다(정해진 SELECT, 임의 SQL 없음). 세션은 호출한 쪽이 읽기 전용으로 연다.
- 입력은 Pydantic으로 검증하고, 검증 실패는 오류 결과로 돌려준다.
- 결과는 '데이터'다. 공지 원문 전체는 넘기지 않고 구조화 정보와 짧은 인용만 넘긴다.
- 사용자를 대신한 신청·제출·이메일 발송 도구는 없다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.agent.clock import STATUS_LABELS, STATUSES, ReferenceClock, recruit_status
from backend.agent.eligibility import EligibilityResult, evaluate
from backend.agent.intent import TermIntent, classify_terms, profile_expressible
from backend.agent.profile import PROFILE_FIELDS, LanguageScore, UserProfile, grounded_fields
from backend.db.models import CATEGORIES, Notice, Source
from backend.db.repository import meta_staleness

MAX_QUOTE = 120
BAD_PARSE = ("failed", "partial", "unsupported")
DEFAULT_STATUSES = ("open", "rolling", "unknown_period")  # 일반 추천: 마감·예정은 명시 요청 시에만


# ── 입력 스키마 ─────────────────────────────────────────────────────────────

class SearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keywords: str | None = Field(default=None, max_length=50)
    categories: list[Literal[CATEGORIES]] | None = Field(default=None, max_length=6)  # type: ignore[valid-type]
    status: list[Literal[STATUSES]] | None = Field(default=None, max_length=5)  # type: ignore[valid-type]
    deadline_from: date | None = None
    deadline_to: date | None = None
    open_from: date | None = None   # 신청 기간이 이 범위와 겹치는(그 기간에 신청할 수 있는) 공지
    open_to: date | None = None
    exclude_ineligible: bool = False
    limit: int = Field(default=10, ge=1, le=10)

    @field_validator("deadline_to")
    @classmethod
    def _order(cls, v, info):
        f = info.data.get("deadline_from")
        if v and f and v < f:
            raise ValueError("deadline_to는 deadline_from 이후여야 함")
        return v

    @field_validator("open_to")
    @classmethod
    def _order_open(cls, v, info):
        f = info.data.get("open_from")
        if v and f and v < f:
            raise ValueError("open_to는 open_from 이후여야 함")
        return v


class NoticeIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    notice_id: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_:\-]+$")


class ProfileArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    department: str | None = Field(default=None, max_length=40)
    year: int | None = Field(default=None, ge=1, le=6)
    enrollment: Literal["재학", "휴학", "졸업"] | None = None
    degree: Literal["학부", "대학원"] | None = None
    school_member: bool | None = None
    interests: list[str] | None = Field(default=None, max_length=8)
    gpa: float | None = Field(default=None, ge=0, le=4.5)
    language_scores: list[LanguageScore] | None = Field(default=None, max_length=4)
    graduation: str | None = Field(default=None, pattern=r"^\d{4}-\d{1,2}$")


ARG_MODELS: dict[str, type[BaseModel]] = {
    "search_notices": SearchArgs, "get_notice_detail": NoticeIdArgs,
    "check_eligibility": NoticeIdArgs, "set_user_profile": ProfileArgs,
}

_CAT = list(CATEGORIES)
TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {"name": "search_notices",
     "description": "교내 공지를 조건으로 검색한다. 기본은 모집 중·상시 모집·기간 미확인 공지만 찾는다. "
                    "마감·모집 예정 공지는 사용자가 요청할 때만 status로 지정한다. "
                    "'N월에 신청할 수 있는'은 open_from/open_to(신청 기간이 겹침), 'N월에 마감하는'은 deadline_from/deadline_to(마감일)로 구분한다. "
                    "기간 조건을 쓸 때는 status를 비워 둔다(기간과 기준 시각으로 상태가 정해지고, 이미 마감된 공지는 범위 전체가 과거일 때만 포함).",
     "parameters": {"type": "object", "additionalProperties": False, "properties": {
         "keywords": {"type": "string", "description": "제목·요약·본문에서 찾을 낱말(공백으로 구분, 50자 이내)"},
         "categories": {"type": "array", "items": {"type": "string", "enum": _CAT}},
         "status": {"type": "array", "items": {"type": "string", "enum": list(STATUSES)},
                    "description": "open=모집 중, upcoming=모집 예정, closed=마감, rolling=상시, unknown_period=기간 미확인"},
         "deadline_from": {"type": "string", "description": "마감일 범위 시작(YYYY-MM-DD, 포함)"},
         "deadline_to": {"type": "string", "description": "마감일 범위 끝(YYYY-MM-DD, 포함)"},
         "open_from": {"type": "string", "description": "이 기간에 신청할 수 있는 공지: 범위 시작(YYYY-MM-DD, 포함)"},
         "open_to": {"type": "string", "description": "이 기간에 신청할 수 있는 공지: 범위 끝(YYYY-MM-DD, 포함)"},
         "exclude_ineligible": {"type": "boolean", "description": "사용자 조건으로 '지원 불가'가 확실한 공지만 뺀다(판단 불가는 남긴다)"},
         "limit": {"type": "integer", "minimum": 1, "maximum": 10}}}},
    {"name": "get_notice_detail",
     "description": "공지 1건의 신청 기간·지원 자격·제출 서류·신청 방법·원문 링크와 각 항목의 확인 상태를 조회한다.",
     "parameters": {"type": "object", "additionalProperties": False, "required": ["notice_id"],
                    "properties": {"notice_id": {"type": "string", "description": "검색 결과의 notice_id"}}}},
    {"name": "check_eligibility",
     "description": "세션에 저장된 사용자 조건으로 공지 1건의 지원 가능 여부를 규칙 엔진으로 판정한다"
                    "(eligible/ineligible/unknown). 판정은 이 결과를 그대로 쓴다.",
     "parameters": {"type": "object", "additionalProperties": False, "required": ["notice_id"],
                    "properties": {"notice_id": {"type": "string"}}}},
    {"name": "set_user_profile",
     "description": "사용자가 대화에서 직접 말한 조건만 저장한다(추측 금지). 이름·학번·연락처는 받지 않는다.",
     "parameters": {"type": "object", "additionalProperties": False, "properties": {
         "department": {"type": "string", "description": "학과명(사용자가 말한 그대로)"},
         "year": {"type": "integer", "minimum": 1, "maximum": 6},
         "enrollment": {"type": "string", "enum": ["재학", "휴학", "졸업"]},
         "degree": {"type": "string", "enum": ["학부", "대학원"]},
         "school_member": {"type": "boolean", "description": "본교 학생이라고 직접 말했을 때만 true"},
         "interests": {"type": "array", "items": {"type": "string"}},
         "gpa": {"type": "number", "description": "직전 학기 평점(4.5 만점)"},
         "language_scores": {"type": "array", "items": {"type": "object", "properties": {
             "test": {"type": "string"}, "score": {"type": "number"}}, "required": ["test", "score"]}},
         "graduation": {"type": "string", "description": "졸업 또는 졸업 예정 시기 YYYY-MM"}}}},
]


# ── 데이터 접근(읽기 전용) ───────────────────────────────────────────────────

@dataclass
class NoticeView:
    key: str
    notice: Notice
    meta: Any
    is_mock: bool
    stale: list[str]
    attachments: list[Any] = field(default_factory=list)

    @property
    def bad_attachments(self) -> list[str]:
        return [a.filename for a in self.attachments
                if a.download_status != "ok" or a.parse_status in BAD_PARSE or a.parse_status == "pending"]


def notice_key(n: Notice) -> str:
    return f"{n.source}:{n.source_id}"


def load_views(s: Session, enabled_sources: list[str], keys: list[str] | None = None) -> list[NoticeView]:
    if not enabled_sources:
        raise ValueError("enabled_sources가 비어 있음")
    stmt = (select(Notice, Source.is_mock).join(Source, Source.code == Notice.source)
            .where(Notice.source.in_(enabled_sources))
            .options(selectinload(Notice.meta), selectinload(Notice.attachments))
            .order_by(Notice.posted_at.desc().nulls_last(), Notice.id.desc()))
    out = []
    for n, is_mock in s.execute(stmt).all():
        k = notice_key(n)
        if keys is not None and k not in keys:
            continue
        stale = [] if n.meta is None else meta_staleness(s, n.id)
        out.append(NoticeView(key=k, notice=n, meta=n.meta, is_mock=bool(is_mock),
                              stale=["no_meta"] if n.meta is None else stale,
                              attachments=sorted(n.attachments, key=lambda a: (a.filename, a.source_url))))
    return out


def resolve(s: Session, enabled_sources: list[str], notice_id: str) -> NoticeView | None:
    """'mock_site:1009' 또는 출처 안에서 유일한 '1009'."""
    views = load_views(s, enabled_sources)
    exact = [v for v in views if v.key == notice_id]
    if exact:
        return exact[0]
    bare = [v for v in views if v.notice.source_id == notice_id]
    return bare[0] if len(bare) == 1 else None


def analysis_state(v: NoticeView) -> str:
    if v.meta is None:
        return "missing"
    if v.meta.extraction_status == "failed":
        return "failed"
    if v.stale:
        return "stale"
    return "fresh"


def eligibility_limits(v: NoticeView) -> list[str]:
    """지원 가능·불가를 단정하지 못하게 하는 사유."""
    lim = []
    st = analysis_state(v)
    if st == "missing":
        lim.append("분석 결과 없음")
    elif st == "failed":
        lim.append("분석 실패")
    elif st == "stale":
        lim.append("원문·첨부가 바뀐 뒤 분석이 갱신되지 않음(오래된 분석)")
    if v.meta is not None and v.meta.extraction_status != "failed":
        fs = (v.meta.field_status or {}).get("eligibility") or {}
        if fs.get("status") != "confirmed":
            lim.append(f"지원 자격 확인 상태: {fs.get('status', 'unknown')}" +
                       (f" — {fs['reason']}" if fs.get("reason") else ""))
    if v.bad_attachments:
        lim.append("분석 실패·불완전·미지원 첨부: " + ", ".join(v.bad_attachments))
    return lim


def judge(v: NoticeView, profile: UserProfile, clock: ReferenceClock, school_names: tuple[str, ...]) -> EligibilityResult:
    items = (v.meta.eligibility or {}).get("items", []) if v.meta is not None else []
    return evaluate(items, profile, ref=clock.now().date(), school_names=school_names, limits=eligibility_limits(v))


def _period(v: NoticeView, now: datetime) -> dict[str, Any]:
    m = v.meta
    status, note = recruit_status(m, now)
    d: dict[str, Any] = {"status": status, "status_label": STATUS_LABELS[status], "status_note": note,
                         "apply_start": None, "apply_end": None, "end_time": None, "end_time_specified": False}
    if m is not None and m.extraction_status != "failed":
        d["apply_start"] = m.apply_start_date.isoformat() if m.apply_start_date else None
        d["apply_end"] = m.apply_end_date.isoformat() if m.apply_end_date else None
        d["end_time"] = m.apply_end_time.strftime("%H:%M") if m.apply_end_time else None
        d["end_time_specified"] = bool(m.apply_end_time_specified)
        if m.apply_end_date and not m.apply_end_time_specified:
            d["end_time_note"] = "원문에 마감 시각이 없어 마감일 23:59:59까지로 계산"
        if status == "open" and m.apply_end_at is not None:
            d["days_left"] = (m.apply_end_at.date() - now.date()).days
    return d


def _q(s: str | None) -> str | None:
    if s is None:
        return None
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= MAX_QUOTE else s[:MAX_QUOTE] + "…"


# ── 도구 실행 ────────────────────────────────────────────────────────────────

@dataclass
class ToolContext:
    session: Session
    enabled_sources: list[str]
    clock: ReferenceClock
    school_names: tuple[str, ...]
    profile: UserProfile
    user_texts: list[str]
    # 이번 질문에서 검색을 좁히지 않은 본인 자격 낱말(답변에 코드가 안내 문장을 붙인다)
    relaxed_self_terms: list[str] = field(default_factory=list)
    # Agent가 모델이 낸 검색 낱말을 사용자 발화로 다시 확인할 때만 True. 목록 API(/api/notices)는 사용자가 직접
    # 입력한 낱말이므로 그대로 모두 필수로 쓴다(API 동작 유지).
    interpret_terms: bool = False


def _base(ctx: ToolContext, views: list[NoticeView] | None = None) -> dict[str, Any]:
    d = ctx.clock.describe()
    mock = any(v.is_mock for v in views) if views else None
    return {"reference_time": d["reference_time"], "demo_mode": d["demo_mode"],
            **({"mock_data": True, "mock_notice": "가상 데이터: 개발·시연용으로 창작한 공지"} if mock else {})}


# 검색 동의어(기본 표현). 낱말 하나를 같은 뜻의 표현 중 하나라도 있으면 맞는 것으로 넓힐 뿐,
# 사용자가 준 낱말을 지우거나 다른 조건으로 바꾸지 않는다(여러 낱말은 계속 모두 맞아야 함).
SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("ai", "인공지능"),
    ("공모전", "경진대회", "공모", "챌린지", "콘테스트"),
    ("장학", "장학금", "장학생"),
    ("취업", "채용", "구직"),
    ("인턴", "인턴십", "현장실습"),
    ("소프트웨어", "sw"),
    ("코딩", "프로그래밍"),
    ("창업", "스타트업"),
    ("해외", "글로벌"),
    ("봉사", "자원봉사"),
    ("토익", "toeic"),
    ("토플", "toefl"),
)


def expand_term(term: str) -> tuple[str, ...]:
    """낱말 → (원래 낱말, 동의어...). 동의어 표에 없으면 원래 낱말만."""
    t = term.lower()
    for g in SYNONYM_GROUPS:
        if t in g:
            return (t, *(x for x in g if x != t))
    return (t,)


# 검색 낱말을 글자로 품지만 뜻이 다른 낱말(이 낱말 안에서만 나오면 일치로 보지 않음)
FALSE_FRIENDS: dict[str, tuple[str, ...]] = {
    "공모": ("공모주",),
    "장학": ("장학사",),
}


def _contains(text: str, term: str) -> bool:
    if re.fullmatch(r"[a-z0-9]+", term):  # 영문 약어(ai·sw)는 다른 영단어 속 글자와 섞이지 않게 경계를 본다
        return re.search(rf"(?<![a-z]){re.escape(term)}(?![a-z])", text) is not None
    if term in text:
        friends = FALSE_FRIENDS.get(term)
        if not friends:
            return True
        masked = text
        for f in friends:
            masked = masked.replace(f, " ")
        return term in masked
    # 띄어쓰기 차이('코딩테스트' ↔ '코딩 테스트')는 같은 말로 본다(한글 낱말)
    nospace = re.sub(r"\s+", "", term)
    return len(nospace) >= 2 and nospace in re.sub(r"\s+", "", text)


_SYN_WORDS = sorted({w for g in SYNONYM_GROUPS for w in g if re.search(r"[가-힣]", w) and len(w) >= 2}, key=len, reverse=True)


def split_terms(keywords: str | None) -> list[str]:
    """검색 낱말 나누기: 공백 외에 영문·한글이 붙은 말('AI공모전')과 동의어 표의 낱말로 끝나는 합성어
    ('인공지능공모전')도 나눈다. 나눈 낱말도 모두 맞아야 한다(사용자가 준 조건을 넓히지 않음)."""
    out: list[str] = []
    for raw in re.split(r"\s+", (keywords or "").lower()):
        for part in re.sub(r"(?<=[a-z])(?=[가-힣])|(?<=[가-힣])(?=[a-z])", " ", raw).split():
            for w in _SYN_WORDS:
                if part != w and part.endswith(w) and len(part) - len(w) >= 2:
                    out += [part[: -len(w)], w]
                    break
            else:
                out.append(part)
    return [t for t in out if t]


def _kw_score(v: NoticeView, terms: list[str]) -> int:
    title = v.notice.title.lower()
    summary = ((v.meta.summary if v.meta else None) or "").lower()
    body = v.notice.body_text.lower()
    score = 0
    for t in terms:
        variants = expand_term(t)
        if any(_contains(title, x) for x in variants):
            score += 3
        elif any(_contains(summary, x) for x in variants):
            score += 2
        elif any(_contains(body, x) for x in variants):
            score += 1
        else:
            return 0  # 모든 낱말(또는 그 동의어)이 있어야 한다
    return score


def _optional_bonus(v: NoticeView, terms: list[str]) -> int:
    """관심 분야 낱말: 필수가 아니라 맞으면 순서만 앞으로(제목에 있으면 더 앞)."""
    if not terms:
        return 0
    title = v.notice.title.lower()
    rest = (((v.meta.summary if v.meta else None) or "") + " " + v.notice.body_text).lower()
    return sum(2 if any(_contains(title, x) for x in expand_term(t)) else
               1 if any(_contains(rest, x) for x in expand_term(t)) else 0 for t in terms)


def keyword_score(v: NoticeView, terms: list[str]) -> int:
    """검색 도구와 같은 낱말 규칙(새 소식 필터에서 재사용). 0이면 맞지 않음."""
    return _kw_score(v, terms)


def category_of(v: NoticeView) -> str:
    """분류: 분석 결과의 분류(수집한 사이트 분류에서 온 값). 아직 분석하지 않은 공지는 수집한 사이트 분류를
    그대로 쓴다(허용 분류가 아니면 '기타'). AI가 분류를 정하지 않는다는 원칙은 같다."""
    if v.meta is not None and v.meta.category:
        return v.meta.category
    site = v.notice.site_category
    return site if site in CATEGORIES else "기타"


_ORDER = {"open": 0, "rolling": 1, "upcoming": 2, "unknown_period": 3, "closed": 4}


def search_notices(ctx: ToolContext, a: SearchArgs) -> dict[str, Any]:
    now = ctx.clock.now()
    views = load_views(ctx.session, ctx.enabled_sources)
    today = now.date()
    dated = bool(a.deadline_from or a.deadline_to or a.open_from or a.open_to)
    explicit = a.status is not None
    # 기간 조건만 있고 status를 지정하지 않았으면 기간과 기준 시각이 상태를 정한다
    # (모집 예정·과거 범위가 기본 상태 필터와 충돌하지 않도록). 범위가 오늘 이후를 포함하면 이미 마감된 공지는 뺀다.
    statuses = set(a.status) if explicit else (set(STATUSES) if dated else set(DEFAULT_STATUSES))
    window_end = min(x for x in (a.deadline_to, a.open_to, date.max) if x)
    drop_closed = dated and not explicit and window_end >= today
    # 모델이 낸 낱말을 사용자 발화로 다시 확인: 본인 자격·관심 분야·일반 낱말은 검색을 좁히지 않는다
    if ctx.interpret_terms:
        intent = classify_terms(split_terms(a.keywords), ctx.user_texts)
        optional = list(dict.fromkeys(intent.optional + [x.lower() for x in ctx.profile.interests]))
    else:
        intent, optional = TermIntent(required=split_terms(a.keywords)), []
    terms = intent.required
    for r in intent.relaxed:
        if r["as"] == "self" and not profile_expressible(r["term"]) and r["term"] not in ctx.relaxed_self_terms:
            ctx.relaxed_self_terms.append(r["term"])
    has_profile = bool(ctx.profile.provided())
    rows, skipped = [], {"status": 0, "deadline_unknown": 0, "period_unknown": 0, "ineligible": 0}
    for v in views:
        if a.categories and category_of(v) not in a.categories:
            continue
        score = _kw_score(v, terms) if terms else 1
        if score == 0:
            continue
        score = score * 10 + _optional_bonus(v, optional)  # 필수 낱말 점수가 먼저, 관심 분야는 같은 점수 안에서 순서만
        p = _period(v, now)
        start = date.fromisoformat(p["apply_start"]) if p["apply_start"] else None
        end = date.fromisoformat(p["apply_end"]) if p["apply_end"] else None
        if a.deadline_from or a.deadline_to:
            if end is None:
                skipped["deadline_unknown"] += 1
                continue
            if (a.deadline_from and end < a.deadline_from) or (a.deadline_to and end > a.deadline_to):
                continue
        if a.open_from or a.open_to:
            if p["status"] != "rolling":  # 상시 모집은 어느 기간에도 신청할 수 있다
                if end is None and start is None:
                    skipped["period_unknown"] += 1
                    continue
                # 날짜 전체로 비교하므로 연말·연초에 걸친 기간(12/15~1/8)도 두 달 범위 모두와 겹친다
                if (a.open_to and start and start > a.open_to) or (a.open_from and end and end < a.open_from):
                    continue
        if drop_closed and p["status"] == "closed":
            skipped["closed_before_window"] = skipped.get("closed_before_window", 0) + 1
            continue
        if p["status"] not in statuses:
            skipped["status"] += 1
            continue
        row = {"notice_id": v.key, "title": v.notice.title, "category": category_of(v),
               "is_mock": v.is_mock, "analysis_state": analysis_state(v),
               **{k: p[k] for k in ("status", "status_label", "apply_start", "apply_end", "end_time",
                                    "end_time_specified") if k in p}}
        if "days_left" in p:
            row["days_left"] = p["days_left"]
        if has_profile:
            row["eligibility"] = judge(v, ctx.profile, ctx.clock, ctx.school_names).verdict
            if a.exclude_ineligible and row["eligibility"] == "ineligible":
                skipped["ineligible"] += 1
                continue
        rows.append((score, row))
    rows.sort(key=lambda x: (_ORDER[x[1]["status"]], -x[0], x[1]["apply_end"] or "9999-12-31"))
    out = [r for _, r in rows]
    hint = {}
    if dated and explicit and skipped["status"]:
        hint = {"status_filter_note": f"기간 조건에는 맞지만 지정한 status 때문에 빠진 공지 {skipped['status']}건. "
                                      "사용자가 상태를 말하지 않았다면 status를 비우고 다시 찾을 수 있다."}
    if not out:
        hint["zero_result_note"] = ("결과 0건. 사용자가 직접 말하지 않은 조건(낱말 표현 등)만 완화해 1번만 다시 찾을 수 있다. "
                                    "사용자가 말한 분야·기간·상태 조건은 지우지 않는다. 그래도 없으면 결과 없음으로 답한다.")
    return {**_base(ctx, views), "searched_statuses": sorted(statuses, key=_ORDER.get),
            "total_matched": len(out), "returned": min(len(out), a.limit), "results": out[:a.limit], **hint,
            "not_included": {k: n for k, n in skipped.items() if n},
            **({"relaxed_terms": intent.relaxed,
                "relaxed_note": "사용자 본인 자격(self)·관심 분야(interest)·일반 낱말(generic)은 검색을 좁히지 않았다. "
                                "저장할 칸이 없는 본인 자격은 판정에서 해석하지 못한 조건으로 남는다(그 조건이 있는 공지만 판단 보류)."}
               if intent.relaxed else {}),
            **({} if has_profile else {"eligibility_note": "사용자 조건이 없어 지원 가능 여부는 판정하지 않음"})}


def notice_detail(ctx: ToolContext, v: NoticeView) -> dict[str, Any]:
    m = v.meta
    now = ctx.clock.now()
    fs = (m.field_status or {}) if m is not None else {}
    d: dict[str, Any] = {
        **_base(ctx, [v]), "notice_id": v.key, "title": v.notice.title, "is_mock": v.is_mock,
        "url": v.notice.url, "department": v.notice.department,
        "posted_at": v.notice.posted_at.isoformat() if v.notice.posted_at else None,
        "category": category_of(v), "analysis_state": analysis_state(v),
        "period": _period(v, now),
        "attachments": [{"filename": a.filename, "download_status": a.download_status,
                         "parse_status": a.parse_status} for a in v.attachments],
    }
    if v.stale and v.stale != ["no_meta"]:
        d["stale_reasons"] = v.stale
    if m is None or m.extraction_status == "failed":
        d["unavailable"] = "분석 결과가 없어 기간·자격·서류를 확인할 수 없음. 원문 링크를 확인해야 함."
        return d
    el = m.eligibility or {}
    d.update({
        "summary": m.summary,
        "eligibility": {"status": (fs.get("eligibility") or {}).get("status"),
                        "reason": (fs.get("eligibility") or {}).get("reason"),
                        "items": [{"text": i["text"], "source": i.get("source"), "quote": _q(i.get("quote"))}
                                  for i in el.get("items", [])]},
        "required_documents": {"status": (fs.get("required_documents") or {}).get("status"),
                               "reason": (fs.get("required_documents") or {}).get("reason"),
                               "none_required": bool((fs.get("required_documents") or {}).get("none_required")),
                               "items": [{"text": x["text"], "source": x.get("source"), "quote": _q(x.get("quote"))}
                                         for x in (m.required_documents or [])]},
        "apply_method": m.apply_method, "capacity": m.capacity,
        "period_status": (fs.get("apply_period") or {}).get("status"),
        "conflicts": m.conflicts or [],
        "unverifiable": fs.get("unverifiable") or [],
    })
    yi = (fs.get("apply_period") or {}).get("year_inferred")
    if yi:
        d["period"]["year_inferred"] = yi
    return d


def run_tool(ctx: ToolContext, name: str, raw_args: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """(결과, 검증된 입력). 입력 오류·없는 도구·없는 공지는 오류 결과로 돌려준다."""
    model = ARG_MODELS.get(name)
    if model is None:
        return {"error": "unknown_tool", "message": f"없는 도구: {name}"}, None
    try:
        args = model.model_validate(raw_args or {})
    except ValidationError as e:
        return {"error": "invalid_arguments",
                "details": [f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()][:5]}, None
    clean = args.model_dump(mode="json", exclude_none=True)
    if name == "search_notices":
        return search_notices(ctx, args), clean
    if name == "set_user_profile":
        return set_user_profile(ctx, args), {"fields": sorted(clean)}  # 값은 기록하지 않는다
    v = resolve(ctx.session, ctx.enabled_sources, args.notice_id)
    if v is None:
        return {"error": "not_found", "message": "해당 notice_id의 공지가 없음(검색 결과의 notice_id를 쓰세요)"}, clean
    if name == "get_notice_detail":
        return notice_detail(ctx, v), clean
    r = judge(v, ctx.profile, ctx.clock, ctx.school_names)
    return {**_base(ctx, [v]), "notice_id": v.key, "title": v.notice.title,
            "profile_fields_used": ctx.profile.provided(), **r.to_dict()}, clean


def set_user_profile(ctx: ToolContext, a: ProfileArgs) -> dict[str, Any]:
    proposed = a.model_dump(exclude_none=True)
    ok, rejected = grounded_fields(proposed, ctx.user_texts, ctx.school_names)
    before = ctx.profile
    if ok:
        ctx.profile = ctx.profile.merged(UserProfile.model_validate(ok))
    out = {"saved_fields": sorted(ok), "rejected": rejected,
           "profile_fields": ctx.profile.provided(),
           "note": "사용자가 직접 말한 값만 저장함. 거부된 항목은 사용자에게 직접 확인해야 함."}
    if ctx.profile != before:
        out["profile_changed"] = ("사용자 조건이 바뀌어 이전 지원 판정·검색 결과는 쓸 수 없음. "
                                  "판정이 필요하면 check_eligibility를 다시 호출해야 함.")
    return out


__all__ = ["TOOL_DECLARATIONS", "ToolContext", "run_tool", "load_views", "judge", "notice_detail",
           "NoticeView", "PROFILE_FIELDS", "analysis_state", "category_of", "eligibility_limits", "resolve"]
