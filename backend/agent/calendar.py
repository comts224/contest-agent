"""신청 마감일 캘린더 정보(ICS 파일·Google 캘린더 추가 링크). 읽기 전용, Gemini 호출 없음.

- 검증된 마감일만 일정으로 만든다: 분석 최신(fresh), 신청 기간 확인 상태 confirmed, 출처 간 기간 충돌 없음,
  마감일 있음, 기준 시각으로 아직 마감 전, 원문에 모집 취소 표시 없음.
- 원문에 마감 시각이 없으면 종일 일정으로 만든다(임의 시각을 넣지 않음).
- 한계: ICS·Google 추가 링크는 일정을 한 번 복사할 뿐이라, 이미 추가한 일정은 공지가 바뀌어도 자동으로 고쳐지지 않는다.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlencode

from backend.agent.tools import NoticeView, analysis_state
from backend.changes.signals import detect_cancellation
from backend.db.repository import KST

TIMEZONE = "Asia/Seoul"
EVENT_MINUTES = 30
PERIOD_CONFLICT_FIELDS = {"apply_start", "apply_end", "apply_period"}
LIMITATION = ("캘린더에 추가한 일정은 공지 마감이 바뀌어도 자동으로 갱신되지 않습니다. "
              "새 소식의 '중요 변경'을 확인한 뒤 일정을 직접 고치세요.")
REASONS = {
    "analysis_missing": "분석 결과가 없어 마감일을 확인하지 못했습니다.",
    "analysis_failed": "공지 분석에 실패해 마감일을 확인하지 못했습니다.",
    "analysis_stale": "원문·첨부가 바뀐 뒤 분석이 갱신되지 않아 마감일을 확정할 수 없습니다.",
    "period_unconfirmed": "신청 기간을 확정하지 못했습니다. 원문을 확인하세요.",
    "period_conflict": "본문과 첨부의 신청 기간이 서로 달라 마감일을 확정할 수 없습니다.",
    "no_deadline": "상시·수시 모집 등 마감일이 없는 공지입니다.",
    "deadline_passed": "기준 시각으로 이미 마감된 공지입니다.",
    "cancelled": "원문에 모집 취소 표시가 있습니다.",
}


def unavailable_reason(v: NoticeView, now: datetime) -> str | None:
    """일정을 만들 수 없는 사유 코드. None이면 만들 수 있음."""
    st = analysis_state(v)
    if st != "fresh":
        return {"missing": "analysis_missing", "failed": "analysis_failed"}.get(st, "analysis_stale")
    m = v.meta
    if detect_cancellation(v.notice.title, v.notice.body_text).cancelled:
        return "cancelled"
    if m.apply_type == "rolling":
        return "no_deadline"
    if any((c or {}).get("field") in PERIOD_CONFLICT_FIELDS for c in (m.conflicts or [])):
        return "period_conflict"
    if ((m.field_status or {}).get("apply_period") or {}).get("status") != "confirmed" or m.apply_type != "period":
        return "period_unconfirmed"
    if m.apply_end_date is None or m.apply_end_at is None:
        return "no_deadline"
    if now > m.apply_end_at:
        return "deadline_passed"
    return None


def _docs(v: NoticeView) -> list[str]:
    seen, out = set(), []
    for d in (v.meta.required_documents or []):
        t = (d or {}).get("text")
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def calendar_info(v: NoticeView, now: datetime) -> dict[str, Any]:
    reason = unavailable_reason(v, now)
    base: dict[str, Any] = {"notice_id": v.key, "available": reason is None, "reason_code": reason,
                            "reason": REASONS.get(reason) if reason else None, "event": None, "ics_url": None,
                            "google_url": None, "limitations": [LIMITATION]}
    if reason is not None:
        return base
    m = v.meta
    timed = bool(m.apply_end_time_specified and m.apply_end_time is not None)
    title = f"{v.notice.title} - 신청 마감" + ("" if timed else " (마감 시각 미명시)")
    when = (f"{m.apply_end_date.isoformat()} {m.apply_end_time.strftime('%H:%M')} ({TIMEZONE})" if timed
            else f"{m.apply_end_date.isoformat()} (원문에 마감 시각이 없음)")
    lines = [f"신청 마감: {when}", f"원문: {v.notice.url}"]
    docs = _docs(v)
    if docs:
        lines.append("제출 서류: " + ", ".join(docs))
    if v.is_mock:
        lines.append("가상 데이터: 개발·시연용으로 창작한 공지")
    lines.append("이 일정은 공지가 바뀌어도 자동으로 고쳐지지 않습니다. 원문을 다시 확인하세요.")
    event: dict[str, Any] = {"title": title, "all_day": not timed, "time_specified": timed, "timezone": TIMEZONE,
                             "start": None, "end": None, "date": None, "description": "\n".join(lines),
                             "url": v.notice.url}
    if timed:
        end = datetime.combine(m.apply_end_date, m.apply_end_time, tzinfo=KST)
        event["start"] = (end - timedelta(minutes=EVENT_MINUTES)).isoformat()
        event["end"] = end.isoformat()
    else:
        event["date"] = m.apply_end_date.isoformat()
    base["event"] = event
    base["ics_url"] = f"/api/notices/{v.key}/calendar.ics"
    base["google_url"] = google_url(event)
    return base


def _utc(dt_iso: str) -> str:
    return datetime.fromisoformat(dt_iso).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _all_day_range(d: str) -> tuple[str, str]:
    day = date.fromisoformat(d)
    return day.strftime("%Y%m%d"), (day + timedelta(days=1)).strftime("%Y%m%d")


def google_url(event: dict[str, Any]) -> str:
    if event["all_day"]:
        a, b = _all_day_range(event["date"])
    else:
        a, b = _utc(event["start"]), _utc(event["end"])
    q = {"action": "TEMPLATE", "text": event["title"], "dates": f"{a}/{b}", "ctz": TIMEZONE,
         "details": event["description"]}
    return "https://calendar.google.com/calendar/render?" + urlencode(q, quote_via=quote)


# ── ICS(RFC 5545) ──────────────────────────────────────────────────────────

def _esc(s: str) -> str:
    return (s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\n").replace("\n", "\\n"))


def _fold(line: str) -> str:
    """한 줄 75옥텟 이하로 접는다(UTF-8 문자를 자르지 않음)."""
    out, cur = [], b""
    for ch in line:
        b = ch.encode("utf-8")
        limit = 75 if not out else 74  # 이어지는 줄은 앞의 공백 1옥텟 포함
        if len(cur) + len(b) > limit:
            out.append(cur.decode("utf-8"))
            cur = b""
        cur += b
    out.append(cur.decode("utf-8"))
    return "\r\n ".join(out)


def to_ics(info: dict[str, Any], stamp: datetime) -> str:
    e = info["event"]
    if not info["available"] or e is None:
        raise ValueError("캘린더 일정을 만들 수 없는 공지")
    uid_when = e["date"] if e["all_day"] else _utc(e["end"])
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//contest-agent//notice-deadline//KO", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", "BEGIN:VEVENT",
             f"UID:{info['notice_id'].replace(':', '-')}-apply-end-{uid_when}@contest-agent.local",
             f"DTSTAMP:{stamp.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"]
    if e["all_day"]:
        a, b = _all_day_range(e["date"])
        lines += [f"DTSTART;VALUE=DATE:{a}", f"DTEND;VALUE=DATE:{b}"]
    else:
        lines += [f"DTSTART:{_utc(e['start'])}", f"DTEND:{_utc(e['end'])}"]
    lines += [f"SUMMARY:{_esc(e['title'])}", f"DESCRIPTION:{_esc(e['description'])}", f"URL:{e['url']}",
              "TRANSP:TRANSPARENT", "END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(_fold(x) for x in lines) + "\r\n"
