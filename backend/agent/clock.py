"""기준 시각과 모집 상태 계산(Asia/Seoul). 모집 상태는 저장하지 않고 기준 시각으로 계산한다."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any, Callable
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")

STATUS_LABELS = {
    "open": "모집 중",
    "upcoming": "모집 예정",
    "closed": "마감",
    "rolling": "상시 모집",
    "unknown_period": "신청 기간 미확인",
}
STATUSES = tuple(STATUS_LABELS)


@dataclass(frozen=True)
class ReferenceClock:
    """mode=real: 실제 현재 시각(Asia/Seoul). mode=demo: 고정 시연 시각."""

    mode: str
    demo_at: datetime
    _now: Callable[[], datetime] = lambda: datetime.now(KST)

    @classmethod
    def from_settings(cls, settings: Any) -> ReferenceClock:
        d = date.fromisoformat(settings.reference_date)
        t = time.fromisoformat(settings.reference_time)
        return cls(mode=settings.clock_mode, demo_at=datetime.combine(d, t, tzinfo=KST))

    def now(self) -> datetime:
        return self.demo_at if self.mode == "demo" else self._now().astimezone(KST)

    def describe(self) -> dict[str, Any]:
        now = self.now()
        return {"reference_time": now.strftime("%Y-%m-%d %H:%M"), "timezone": "Asia/Seoul",
                "demo_mode": self.mode == "demo",
                "label": f"기준 시각 {now.strftime('%Y-%m-%d %H:%M')} (Asia/Seoul, "
                         f"{'시연용 고정 시각' if self.mode == 'demo' else '실제 현재 시각'})"}


def recruit_status(m: Any, now: datetime) -> tuple[str, str | None]:
    """(상태, 보충 설명). m은 NoticeMeta(또는 같은 속성을 가진 객체), None이면 분석 결과 없음."""
    if m is None or m.extraction_status == "failed":
        return "unknown_period", "분석 결과 없음" if m is None else "분석 실패"
    period = (m.field_status or {}).get("apply_period") or {}
    if m.apply_type == "rolling":
        return "rolling", None
    if period.get("status") in ("conflict", "unknown") or m.apply_type == "unknown":
        return "unknown_period", period.get("reason") or "신청 기간을 확인하지 못함"
    start = None
    if m.apply_start_date is not None:
        start = datetime.combine(m.apply_start_date, m.apply_start_time or time(0, 0), tzinfo=KST)
    if m.apply_end_at is None:
        if start is not None and now < start:
            return "upcoming", "마감일 미확인"
        return "unknown_period", "마감일을 확인하지 못함"
    if now > m.apply_end_at:
        return "closed", None
    if start is not None and now < start:
        return "upcoming", None
    return "open", None if start is not None else "시작일 미확인"
