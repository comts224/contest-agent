"""day2 시나리오 끝-끝 확인: 실제 수집기(HTTP) → 변경 감지. Gemini 없음(분석 필드는 관측하지 않음)."""

from __future__ import annotations

from sqlalchemy import select

from backend.changes.detect import detect_changes
from backend.db.models import Notice, NoticeChange
from backend.tests.collector.conftest import T1, T2, mock_server


def test_day2_collect_then_detect(collect, session_factory):
    with mock_server() as base:
        collect(base, at=T1)
    with session_factory() as s:
        assert detect_changes(s, ["mock_site"], run_id=None, now=T1).baseline
        s.commit()
    with mock_server(scenario="day2") as base:
        report, _ = collect(base, at=T2)
    assert report.status == "succeeded", report.errors
    assert (report.notices_new, report.notices_changed) == (2, 2)  # 1033·1034 / 1001·1006 (1004 조회수는 변경 아님)
    with session_factory() as s:
        rep = detect_changes(s, ["mock_site"], run_id=None, now=T2)
        s.commit()
        rows = s.execute(select(Notice.source_id, NoticeChange).join(Notice, Notice.id == NoticeChange.notice_id)
                         .order_by(NoticeChange.id)).all()
    got = {sid: ch for sid, ch in rows}
    assert rep.new == 2 and {sid for sid, ch in rows if ch.change_type == "new"} == {"1033", "1034"}
    att = got["1001"].changes[0]
    assert got["1001"].change_type == "updated" and att["field"] == "attachments"
    assert att["after"]["content_changed"] == ["공고문.pdf"] and got["1001"].verified
    # 분석 전이라 신청 기간·자격·서류는 아직 비교하지 않음(분석 후 감지), 조회수만 바뀐 1004와 숨겨진 1003은 기록 없음
    assert set(got) == {"1001", "1033", "1034"}
