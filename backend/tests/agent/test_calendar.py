"""캘린더(ICS·Google 링크): 검증된 마감일만, 시각 없으면 종일 일정."""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import update

from backend.agent.calendar import calendar_info, to_ics
from backend.agent.tools import resolve
from backend.db.models import Notice, NoticeMeta
from backend.tests.agent.helpers import CLOCK, add_notice

pytestmark = pytest.mark.usefixtures("migrated")
NOW = CLOCK.now()  # 2026-12-28 12:00 KST


def view(db, sid):
    return resolve(db, ["mock_site"], sid)


def test_timed_deadline_is_30min_event_ending_at_deadline(db):
    add_notice(db, "9101", "[가상] AI 공모전", end=date(2027, 1, 9), end_time=time(17, 0), docs=["참가신청서", "기획서"])
    info = calendar_info(view(db, "9101"), NOW)
    e = info["event"]
    assert info["available"] and info["reason_code"] is None
    assert (e["all_day"], e["time_specified"]) == (False, True)
    assert e["start"] == "2027-01-09T16:30:00+09:00" and e["end"] == "2027-01-09T17:00:00+09:00"
    assert e["title"] == "[가상] AI 공모전 - 신청 마감"
    assert "제출 서류: 참가신청서, 기획서" in e["description"] and "가상 데이터" in e["description"]
    assert "자동으로 고쳐지지 않습니다" in e["description"] and info["limitations"]
    q = parse_qs(urlparse(info["google_url"]).query)
    assert q["dates"] == ["20270109T073000Z/20270109T080000Z"] and q["ctz"] == ["Asia/Seoul"]
    assert info["ics_url"] == "/api/notices/mock_site:9101/calendar.ics"


def test_deadline_without_time_is_all_day_and_no_time_invented(db):
    add_notice(db, "9102", "[가상] 장학금", end=date(2027, 1, 15), end_time=None)
    info = calendar_info(view(db, "9102"), NOW)
    e = info["event"]
    assert e["all_day"] and not e["time_specified"] and e["start"] is None and e["end"] is None
    assert e["date"] == "2027-01-15" and e["title"].endswith("(마감 시각 미명시)")
    assert "23:59" not in e["description"]
    assert parse_qs(urlparse(info["google_url"]).query)["dates"] == ["20270115/20270116"]
    ics = to_ics(info, datetime(2026, 12, 30, tzinfo=timezone.utc))
    assert "DTSTART;VALUE=DATE:20270115" in ics and "DTEND;VALUE=DATE:20270116" in ics
    assert "T235959" not in ics


def test_ics_format_crlf_folding_escaping(db):
    add_notice(db, "9103", "[가상] 긴 제목, 세미콜론; 포함된 공모전 " + "가" * 40, end=date(2027, 1, 9),
               end_time=time(17, 0))
    ics = to_ics(calendar_info(view(db, "9103"), NOW), datetime(2026, 12, 30, tzinfo=timezone.utc))
    assert ics.startswith("BEGIN:VCALENDAR\r\n") and ics.endswith("END:VCALENDAR\r\n")
    assert "\n" not in ics.replace("\r\n", "")
    for line in ics.split("\r\n"):
        assert len(line.encode("utf-8")) <= 75
    unfolded = ics.replace("\r\n ", "")
    assert "SUMMARY:[가상] 긴 제목\\, 세미콜론\\; 포함된" in unfolded
    assert "UID:mock_site-9103-apply-end-20270109T080000Z@contest-agent.local" in unfolded
    assert "DTSTART:20270109T073000Z" in unfolded and "DTEND:20270109T080000Z" in unfolded


def _set(db, sid, **values):
    nid = db.execute(Notice.__table__.select().where(Notice.source_id == sid)).first().id
    db.execute(update(NoticeMeta).where(NoticeMeta.notice_id == nid).values(**values))
    db.flush()
    db.expire_all()


@pytest.mark.parametrize("mutate,code", [
    (lambda db: _set(db, "9110", field_status={"apply_period": {"status": "partial"}}), "period_unconfirmed"),
    (lambda db: _set(db, "9110", conflicts=[{"field": "apply_end", "origin": "code", "description": "다름"}]),
     "period_conflict"),
    (lambda db: db.execute(update(Notice).where(Notice.source_id == "9110").values(content_hash="c" * 64)),
     "analysis_stale"),
])
def test_unverified_deadlines_are_not_registered(db, mutate, code):
    add_notice(db, "9110", "[가상] 공모전", end=date(2027, 1, 9), end_time=time(17, 0))
    mutate(db)
    db.flush()
    db.expire_all()
    info = calendar_info(view(db, "9110"), NOW)
    assert not info["available"] and info["reason_code"] == code
    assert info["event"] is None and info["google_url"] is None and info["ics_url"] is None
    with pytest.raises(ValueError):
        to_ics(info, NOW)


def test_rolling_passed_failed_and_cancelled_are_not_registered(db):
    add_notice(db, "9120", "[가상] 상시 장학", apply_type="rolling")
    add_notice(db, "9121", "[가상] 지난 공모전", start=date(2026, 11, 1), end=date(2026, 12, 10))
    add_notice(db, "9122", "[가상] 실패 공지", extraction_status="failed")
    add_notice(db, "9123", "[취소] 겨울 캠프", end=date(2027, 1, 9))
    codes = {sid: calendar_info(view(db, sid), NOW)["reason_code"] for sid in ("9120", "9121", "9122", "9123")}
    assert codes == {"9120": "no_deadline", "9121": "deadline_passed", "9122": "analysis_failed",
                     "9123": "cancelled"}
