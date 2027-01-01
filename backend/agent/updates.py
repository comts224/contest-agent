"""새 소식(신규 공지·중요 변경·마감 임박). 읽기 전용, Gemini 호출 없음.

- 신규·중요 변경은 통합 갱신의 변경 감지 기록(notice_changes)에서만 가져온다. 기준점이 없으면(initialized=false)
  신규·변경을 판단하지 않는다(모든 공지를 신규로 보여 주지 않음).
- 마감 임박은 기록이 아니라 현재 상태로 계산한다: 분석 최신·신청 기간 확정·모집 중·취소 표시 없음·
  기준 시각의 날짜로부터 N일 이내(달력 날짜, D-0~D-N) 마감이며 마감 시각이 아직 지나지 않음.
- 공지당 1항목. 지원 판정은 카드(규칙 엔진) 값을 그대로 쓴다.
- 새 소식 기간(days)은 실제 감지 시각 기준, 마감 임박은 서비스 기준 시각(SERVICE_CLOCK) 기준이다.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select

from backend.agent.answer import build_card
from backend.agent.calendar import PERIOD_CONFLICT_FIELDS
from backend.agent.tools import ToolContext, analysis_state, category_of, keyword_score, load_views, split_terms
from backend.changes.signals import detect_cancellation
from backend.db.models import Notice, NoticeChange, NoticeSnapshot, RefreshRun

MOCK_NOTE = "가상 데이터: 개발·시연용으로 창작한 공지"
SCOPE_NOTE = "제목·신청 방법의 변경은 감지하지 않습니다. 원문에서 확인하세요."


def _deadline_soon(v, now: datetime, within_days: int) -> dict[str, Any] | None:
    if within_days <= 0 or analysis_state(v) != "fresh":
        return None
    m = v.meta
    if m.apply_type != "period" or m.apply_end_at is None:
        return None
    if ((m.field_status or {}).get("apply_period") or {}).get("status") != "confirmed":
        return None
    if any((c or {}).get("field") in PERIOD_CONFLICT_FIELDS for c in (m.conflicts or [])):
        return None
    days_left = (m.apply_end_at.astimezone(now.tzinfo).date() - now.date()).days  # 달력 날짜 기준(D-N)
    if now > m.apply_end_at or days_left > within_days:
        return None
    if m.apply_start_date is not None and now.date() < m.apply_start_date:
        return None
    if detect_cancellation(v.notice.title, v.notice.body_text).cancelled:
        return None
    return {"apply_end_at": m.apply_end_at.isoformat(), "time_specified": bool(m.apply_end_time_specified),
            "days_left": days_left}


def get_updates(ctx: ToolContext, *, real_now: datetime, after: int | None = None, days: int = 7,
                deadline_within_days: int = 3, categories: list[str] | None = None, keywords: str | None = None,
                hide_ineligible: bool = False, limit: int = 20) -> dict[str, Any]:
    s = ctx.session
    now = ctx.clock.now()
    baseline_at = s.execute(select(func.min(NoticeSnapshot.taken_at))).scalar_one_or_none()
    last = s.execute(select(RefreshRun).where(RefreshRun.finished_at.is_not(None))
                     .order_by(RefreshRun.finished_at.desc()).limit(1)).scalar_one_or_none()
    latest_id = s.execute(select(func.max(NoticeChange.id))).scalar_one_or_none()
    views = {v.notice.id: v for v in load_views(s, ctx.enabled_sources)}
    terms = split_terms(keywords)  # 검색 도구와 같은 낱말 나누기(띄어쓰기·붙은 말)

    def wanted(v) -> bool:
        if categories and category_of(v) not in categories:
            return False
        return keyword_score(v, terms) > 0 if terms else True

    items: dict[int, dict[str, Any]] = {}
    if baseline_at is not None:
        q = (select(NoticeChange).join(Notice, Notice.id == NoticeChange.notice_id)
             .where(Notice.source.in_(ctx.enabled_sources)).order_by(NoticeChange.id))
        q = q.where(NoticeChange.id > after) if after is not None else \
            q.where(NoticeChange.detected_at >= real_now - timedelta(days=days))
        for ch in s.execute(q).scalars():
            v = views.get(ch.notice_id)
            if v is None or not wanted(v):
                continue
            it = items.setdefault(ch.notice_id, {"notice_id": v.key, "kinds": [], "detected_at": None,
                                                 "verified": True, "changes": [], "dedupe_keys": [], "deadline": None})
            kind = "new" if ch.change_type == "new" else "changed"
            if kind not in it["kinds"]:
                it["kinds"].append(kind)
            it["detected_at"] = ch.detected_at.isoformat()
            if kind == "new":
                it["dedupe_keys"].append(f"new:{v.key}")
            else:
                it["dedupe_keys"].append(f"change:{ch.id}")
                for c in ch.changes:
                    it["changes"].append({**c, "change_id": ch.id, "detected_at": ch.detected_at.isoformat()})
                it["verified"] = it["verified"] and bool(ch.verified)
    for nid, v in views.items():
        dl = _deadline_soon(v, now, deadline_within_days)
        if dl is None or not wanted(v):
            continue
        it = items.setdefault(nid, {"notice_id": v.key, "kinds": [], "detected_at": None, "verified": True,
                                    "changes": [], "dedupe_keys": [], "deadline": None})
        it["kinds"].append("deadline_soon")
        it["deadline"] = dl
        it["dedupe_keys"].append(f"deadline_soon:{v.key}:{dl['apply_end_at']}")

    out, hidden = [], 0
    for nid, it in items.items():
        card = build_card(ctx, views[nid], None)
        if hide_ineligible and card["eligibility"]["verdict"] == "ineligible":
            hidden += 1
            continue
        out.append({**it, "card": card})
    detected = sorted((x for x in out if x["detected_at"]), key=lambda x: x["detected_at"], reverse=True)
    deadline_only = sorted((x for x in out if not x["detected_at"]), key=lambda x: x["deadline"]["apply_end_at"])
    ordered = detected + deadline_only
    counts = {k: sum(1 for x in ordered if k in x["kinds"]) for k in ("new", "changed", "deadline_soon")}
    notes = ([MOCK_NOTE] if any(x["card"]["is_mock"] for x in ordered) else []) + [SCOPE_NOTE]
    if baseline_at is None:
        notes.append("아직 기준점(첫 갱신)이 없어 신규·변경 공지를 판단하지 않았습니다.")
    return {
        "detection": {"initialized": baseline_at is not None,
                      "baseline_at": baseline_at.isoformat() if baseline_at else None,
                      "last_refresh": ({"finished_at": last.finished_at.isoformat(), "status": last.status}
                                       if last else None)},
        "cursor": {"latest_change_id": latest_id},
        "counts": counts, "total": len(ordered), "shown": min(limit, len(ordered)), "hidden_ineligible": hidden,
        "items": ordered[:limit], "notes": notes,
    }
