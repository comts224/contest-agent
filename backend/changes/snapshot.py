"""공지 1건의 중요 항목 관측값(정규화)과 항목별 비교·차이 설명. DB는 읽기만 한다.

중요 항목(snap-v1)
- apply_period: 신청 유형·시작일·마감일·마감 시각·시각 명시 여부·확인 상태
- eligibility / required_documents: 항목 문장 + 원문 인용. 문장 집합과 인용 집합이 **둘 다** 바뀌어야 변경으로 본다
  (원문이 그대로인데 AI 표현만 달라진 경우를 변경으로 보지 않기 위해).
- capacity: 모집 인원의 숫자
- attachments: (파일명, SHA-256, 읽기 상태). 추가·삭제·내용 변경·새로 생긴 분석 불가
- cancellation: 원문(제목·본문)의 모집 취소 표시(코드 판별)
제목·신청 방법·조회수·문구 수정은 비교하지 않는다(이번 범위 밖).

분석에서 나오는 항목(apply_period·eligibility·required_documents·capacity)은 분석이 최신(fresh)이고 실패가 아닐 때만
'관측'한다. 분석이 오래됐거나 실패하면 관측하지 않으므로 직전 값이 그대로 남는다(이전에 확인된 정보가 사라지지 않음).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.changes.signals import detect_cancellation, norm_text, numbers_in
from backend.db.models import Attachment, Notice, NoticeMeta
from backend.db.repository import meta_staleness

SNAPSHOT_VERSION = "snap-v1"
FIELDS = ("apply_period", "eligibility", "required_documents", "capacity", "attachments", "cancellation")
ANALYSIS_FIELDS = ("apply_period", "eligibility", "required_documents", "capacity")
LABELS = {"apply_period": "신청 기간", "eligibility": "지원 자격", "required_documents": "제출 서류",
          "capacity": "모집 인원", "attachments": "첨부파일", "cancellation": "모집 취소"}
PERIOD_CONFLICT_FIELDS = {"apply_start", "apply_end", "apply_period"}
UNREADABLE = ("download_failed", "failed", "partial", "unsupported")


@dataclass
class Obs:
    observed: bool
    value: Any = None
    verified: bool = False


@dataclass
class Observation:
    analysis_state: str  # fresh | stale | failed | missing
    analysis_input_hash: str | None
    fields: dict[str, Obs]


def _items(rows: list[Any] | None) -> dict[str, Any]:
    texts, keys, quotes = [], set(), set()
    for r in rows or []:
        t = (r or {}).get("text")
        if t and norm_text(t) not in keys:
            keys.add(norm_text(t))
            texts.append(t)
        q = (r or {}).get("quote")
        if q:
            quotes.add(norm_text(q))
    return {"items": texts, "item_keys": sorted(keys), "quote_keys": sorted(quotes)}


def _att_status(a: Attachment) -> str:
    if a.download_status != "ok":
        return "download_failed" if a.download_status == "failed" else "pending"
    return a.parse_status  # pending | ok | partial | failed | unsupported


def observe(s: Session, n: Notice) -> Observation:
    m: NoticeMeta | None = s.get(NoticeMeta, n.id)
    atts = s.execute(select(Attachment).where(Attachment.notice_id == n.id)
                     .order_by(Attachment.filename, Attachment.source_url)).scalars().all()
    if m is None:
        state = "missing"
    elif m.extraction_status == "failed":
        state = "failed"
    else:
        state = "stale" if meta_staleness(s, n.id) else "fresh"
    fields: dict[str, Obs] = {f: Obs(False) for f in FIELDS}
    if state == "fresh":
        fs = m.field_status or {}
        conflict = any((c or {}).get("field") in PERIOD_CONFLICT_FIELDS for c in (m.conflicts or []))
        pstatus = "conflict" if conflict else ((fs.get("apply_period") or {}).get("status") or "unknown")
        fields["apply_period"] = Obs(True, {
            "type": m.apply_type, "start": m.apply_start_date.isoformat() if m.apply_start_date else None,
            "end": m.apply_end_date.isoformat() if m.apply_end_date else None,
            "end_time": m.apply_end_time.strftime("%H:%M") if m.apply_end_time else None,
            "time_specified": bool(m.apply_end_time_specified), "status": pstatus},
            verified=pstatus == "confirmed" and m.apply_type in ("period", "rolling"))
        e_status = (fs.get("eligibility") or {}).get("status") or "unknown"
        fields["eligibility"] = Obs(True, {**_items((m.eligibility or {}).get("items")), "status": e_status},
                                    verified=e_status == "confirmed")
        d_status = (fs.get("required_documents") or {}).get("status") or "unknown"
        fields["required_documents"] = Obs(True, {**_items(m.required_documents), "status": d_status},
                                           verified=d_status == "confirmed")
        fields["capacity"] = Obs(True, {"text": m.capacity, "numbers": numbers_in(m.capacity)},
                                 verified=True)
    att_value = [{"filename": a.filename, "sha256": a.sha256 if a.download_status == "ok" else None,
                  "status": _att_status(a)} for a in atts]
    fields["attachments"] = Obs(True, att_value, verified=not any(x["status"] in UNREADABLE for x in att_value))
    c = detect_cancellation(n.title, n.body_text)
    fields["cancellation"] = Obs(True, {"cancelled": c.cancelled, "quote": c.quote}, verified=c.cancelled)
    return Observation(state, m.analysis_input_hash if m is not None else None, fields)


# ── 비교 ───────────────────────────────────────────────────────────────────

def _att_key(x: dict[str, Any]) -> tuple[str, str | None, str]:
    st = "ok" if x["status"] == "pending" else x["status"]  # 파싱 대기 → 완료는 변경이 아님
    return x["filename"], x["sha256"], st


def same(field: str, a: Any, b: Any) -> bool:
    if field in ("eligibility", "required_documents"):
        text_same = a.get("item_keys") == b.get("item_keys") or a.get("quote_keys") == b.get("quote_keys")
        return text_same and a.get("status") == b.get("status")
    if field == "capacity":
        return a.get("numbers") == b.get("numbers")
    if field == "attachments":
        return sorted(map(_att_key, a)) == sorted(map(_att_key, b))
    if field == "cancellation":
        return bool(a.get("cancelled")) == bool(b.get("cancelled"))
    return a == b


def display(field: str, v: Any) -> Any:
    """API·기록에 보여 줄 값(비교용 키 제외)."""
    if v is None:
        return None
    if field in ("eligibility", "required_documents"):
        return {"items": v.get("items", []), "status": v.get("status")}
    if field == "capacity":
        return {"text": v.get("text")}
    if field == "apply_period":
        return {k: v.get(k) for k in ("type", "start", "end", "end_time", "time_specified", "status")}
    return v


def _period_text(v: dict[str, Any] | None) -> str:
    if not v:
        return "미확인"
    if v.get("type") == "rolling":
        return "상시 모집"
    if not v.get("end"):
        return "마감일 미확인"
    return v["end"] + (f" {v['end_time']}" if v.get("end_time") else " (시각 미명시)")


def describe(field: str, before: Any, after: Any, verified: bool) -> dict[str, Any]:
    """변경 1건의 기록(before·after는 표시용 값)."""
    entry: dict[str, Any] = {"field": field, "label": LABELS[field], "verified": verified,
                             "before": display(field, before), "after": display(field, after)}
    if field == "apply_period":
        if after.get("status") == "conflict":
            summary = "신청 기간 확인 필요: 출처(본문·첨부)마다 날짜가 다름"
        elif not verified:
            summary = f"신청 기간 확인 필요(확인 상태: {after.get('status')})"
        else:
            summary = f"신청 마감 {_period_text(before)} → {_period_text(after)}"
            if (before or {}).get("start") != after.get("start"):
                summary += f", 시작일 {(before or {}).get('start') or '미확인'} → {after.get('start') or '미확인'}"
    elif field in ("eligibility", "required_documents"):
        b_items = {norm_text(t): t for t in (before or {}).get("items", [])}
        a_items = {norm_text(t): t for t in after.get("items", [])}
        added = [a_items[k] for k in a_items if k not in b_items]
        removed = [b_items[k] for k in b_items if k not in a_items]
        entry["added"], entry["removed"] = added, removed
        parts = []
        if added:
            parts.append("추가: " + ", ".join(added))
        if removed:
            parts.append("삭제: " + ", ".join(removed))
        if not parts:
            parts.append(f"확인 상태 {(before or {}).get('status')} → {after.get('status')}")
        summary = f"{LABELS[field]} 변경 — " + " / ".join(parts)
        if not verified:
            summary += " (확인 필요: 분석이 불완전함)"
    elif field == "capacity":
        summary = f"모집 인원 {(before or {}).get('text') or '미기재'} → {after.get('text') or '미기재'}"
        if not verified:
            summary += " (확인 필요)"
    elif field == "attachments":
        b = {x["filename"]: x for x in before or []}
        a = {x["filename"]: x for x in after or []}
        detail = {"added": sorted(a.keys() - b.keys()), "removed": sorted(b.keys() - a.keys()),
                  "content_changed": sorted(k for k in a.keys() & b.keys()
                                            if a[k]["sha256"] and b[k]["sha256"] and a[k]["sha256"] != b[k]["sha256"]),
                  "unreadable": sorted(k for k in a if a[k]["status"] in UNREADABLE
                                       and (k not in b or b[k]["status"] != a[k]["status"]))}
        entry["before"], entry["after"] = None, detail
        parts = [f"{lab}: {', '.join(detail[k])}" for k, lab in
                 (("added", "추가"), ("removed", "삭제"), ("content_changed", "내용 변경"), ("unreadable", "분석 불가"))
                 if detail[k]]
        summary = "첨부 " + (" / ".join(parts) if parts else "상태 변경")
    else:  # cancellation
        summary = ("원문에 모집 취소 표시가 생김" if after.get("cancelled")
                   else "원문의 모집 취소 표시가 사라짐(확인 필요)")
    entry["summary"] = summary
    return entry
