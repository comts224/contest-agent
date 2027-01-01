"""중요 변경 감지: 기준점·신규·중요 변경·확인 필요·중복 방지·재발생·보호 규칙."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

import pytest
from sqlalchemy import func, select, update

from backend.changes.detect import DetectStateError, detect_changes
from backend.db import hashing
from backend.db.models import Attachment, Notice, NoticeChange, NoticeMeta, NoticeSnapshot, RefreshRun
from backend.db.repository import KST, current_analysis_input, upsert_attachment, upsert_notice
from backend.tests.agent.helpers import SHA, add_notice

pytestmark = pytest.mark.usefixtures("migrated")
SRC = ["mock_site"]
T0 = datetime(2026, 12, 21, 9, 0, tzinfo=KST)


def nid(db, sid):
    return db.execute(select(Notice.id).where(Notice.source_id == sid)).scalar_one()


def run(db, t: datetime):
    rep = detect_changes(db, SRC, run_id=None, now=t)
    db.flush()
    return rep


def changes(db, sid=None):
    q = select(NoticeChange).order_by(NoticeChange.id)
    if sid:
        q = q.where(NoticeChange.notice_id == nid(db, sid))
    return db.execute(q).scalars().all()


def set_meta(db, sid, **values):
    db.execute(update(NoticeMeta).where(NoticeMeta.notice_id == nid(db, sid)).values(**values))
    db.flush()
    db.expire_all()


def resnapshot(db, sid):
    """원문을 바꾼 뒤 '다시 분석된' 상태로 만든다(분석 입력을 현재 값으로)."""
    snap = current_analysis_input(db, nid(db, sid))
    set_meta(db, sid, analysis_input=snap, analysis_input_hash=hashing.analysis_input_hash(snap))


def items(texts, prefix="- "):
    return {"items": [{"text": t, "quote": prefix + t, "source": "body"} for t in texts], "conditions": []}


@pytest.fixture
def base(db):
    add_notice(db, "9001", "[가상] AI 공모전", end=date(2027, 1, 9), end_time=time(17, 0),
               items=["가상대학교 학부 재학생"], docs=["참가신청서"])
    add_notice(db, "9002", "[가상] 장학금", end=date(2027, 1, 8), attachments=[("신청서.hwpx", "ok")])
    rep = run(db, T0)
    assert rep.baseline and rep.snapshots_created == 2
    return db


def test_baseline_creates_snapshots_without_notifications(base):
    assert changes(base) == []
    assert base.execute(select(func.count()).select_from(NoticeSnapshot)).scalar_one() == 2


def test_unchanged_rerun_records_nothing(base):
    rep = run(base, T0 + timedelta(hours=1))
    assert (rep.new, rep.updated, rep.baseline) == (0, 0, False) and changes(base) == []


def test_new_notice_after_baseline_is_recorded_once(base):
    upsert_notice(base, source="mock_site", source_id="9050", url="u", title="[가상] 새 공모전", body_html="<p>b</p>",
                  body_text="b", now=T0 + timedelta(days=1))
    rep = run(base, T0 + timedelta(days=1))
    assert rep.new == 1
    [c] = changes(base, "9050")
    assert c.change_type == "new" and c.changes == [] and c.verified
    run(base, T0 + timedelta(days=2))
    assert len(changes(base, "9050")) == 1  # 다시 기록하지 않음


def test_notice_without_snapshot_from_before_baseline_is_not_new(base):
    upsert_notice(base, source="mock_site", source_id="9051", url="u", title="옛 공지", body_html="<p>b</p>",
                  body_text="b", now=T0 - timedelta(days=3))
    rep = run(base, T0 + timedelta(days=1))
    assert rep.new == 0 and rep.adopted == 1 and changes(base, "9051") == []


def test_deadline_change_is_verified_change(base):
    set_meta(base, "9001", apply_end_date=date(2027, 1, 16))
    rep = run(base, T0 + timedelta(days=1))
    [c] = changes(base, "9001")
    assert rep.updated == 1 and c.change_type == "updated" and c.verified
    [e] = c.changes
    assert e["field"] == "apply_period" and e["before"]["end"] == "2027-01-09" and e["after"]["end"] == "2027-01-16"
    assert e["summary"] == "신청 마감 2027-01-09 17:00 → 2027-01-16 17:00"


def test_reworded_items_with_same_quotes_are_not_changes(base):
    m = items(["가상대학교 학부 재학생"])
    m["items"][0]["text"] = "가상대학교의 학부 재학생"  # AI 표현만 다름(원문 인용 동일)
    set_meta(base, "9001", eligibility=m)
    run(base, T0 + timedelta(days=1))
    assert changes(base, "9001") == []


def test_eligibility_and_documents_change_lists_added_and_removed(base):
    set_meta(base, "9001", eligibility=items(["가상대학교 학부 재학생", "휴학생도 참가 가능"]),
             required_documents=items(["참가신청서", "포트폴리오"])["items"])
    run(base, T0 + timedelta(days=1))
    [c] = changes(base, "9001")
    by = {e["field"]: e for e in c.changes}
    assert by["eligibility"]["added"] == ["휴학생도 참가 가능"] and by["eligibility"]["removed"] == []
    assert by["required_documents"]["added"] == ["포트폴리오"] and c.verified


def test_unverified_change_keeps_confirmed_value_and_is_not_repeated(base):
    # 본문·첨부 충돌 → 신청 기간 미확인(확인 필요). 이전에 확인된 마감일은 보존한다.
    set_meta(base, "9001", apply_end_date=None, apply_end_time=None, apply_end_at=None,
             apply_end_time_specified=False, conflicts=[{"field": "apply_end", "origin": "code", "description": "다름"}])
    run(base, T0 + timedelta(days=1))
    [c] = changes(base, "9001")
    assert not c.verified and c.changes[0]["summary"].startswith("신청 기간 확인 필요")
    assert c.changes[0]["before"]["end"] == "2027-01-09"
    snap = base.get(NoticeSnapshot, nid(base, "9001"))
    stored = snap.snapshot["fields"]["apply_period"]
    assert stored["verified"] and stored["value"]["end"] == "2027-01-09" and "pending" in stored
    run(base, T0 + timedelta(days=2))  # 같은 미확인 값: 다시 기록하지 않음
    assert len(changes(base, "9001")) == 1


def test_stale_or_failed_analysis_does_not_erase_confirmed_values(base):
    base.execute(update(Notice).where(Notice.source_id == "9001").values(content_hash="c" * 64))  # 원문 변경, 미분석
    base.flush()
    rep = run(base, T0 + timedelta(days=1))
    assert rep.updated == 0 and changes(base, "9001") == []
    set_meta(base, "9001", extraction_status="failed", apply_type="unknown", apply_start_date=None,
             apply_end_date=None, apply_end_time=None, apply_end_time_specified=False, apply_end_at=None,
             required_documents=[])
    resnapshot(base, "9001")
    run(base, T0 + timedelta(days=2))
    assert changes(base, "9001") == []
    stored = base.get(NoticeSnapshot, nid(base, "9001")).snapshot["fields"]
    assert stored["apply_period"]["value"]["end"] == "2027-01-09" and stored["required_documents"]["verified"]


def test_real_recurrence_a_b_a_b_is_recorded_each_time(base):
    ends = [date(2027, 1, 16), date(2027, 1, 9), date(2027, 1, 16)]
    for i, d in enumerate(ends, 1):
        set_meta(base, "9001", apply_end_date=d)
        run(base, T0 + timedelta(days=i))
    got = [(c.changes[0]["before"]["end"], c.changes[0]["after"]["end"]) for c in changes(base, "9001")]
    assert got == [("2027-01-09", "2027-01-16"), ("2027-01-16", "2027-01-09"), ("2027-01-09", "2027-01-16")]


def test_unverified_detour_then_recurrence_is_recorded_again(base):
    conflict = dict(apply_end_date=None, apply_end_time=None, apply_end_at=None, apply_end_time_specified=False,
                    conflicts=[{"field": "apply_end", "origin": "code", "description": "다름"}])
    restore = dict(apply_end_date=date(2027, 1, 9), apply_end_time=time(17, 0), apply_end_time_specified=True,
                   apply_end_at=datetime(2027, 1, 9, 17, 0, tzinfo=KST), conflicts=[])
    for i, v in enumerate([conflict, restore, conflict], 1):
        set_meta(base, "9001", **v)
        run(base, T0 + timedelta(days=i))
    assert [c.verified for c in changes(base, "9001")] == [False, False]  # 확인 필요가 다시 생기면 다시 알림


def test_duplicate_fingerprint_is_skipped(base):
    set_meta(base, "9001", apply_end_date=date(2027, 1, 16))
    snap = base.get(NoticeSnapshot, nid(base, "9001"))
    saved = (dict(snap.snapshot), snap.snapshot_hash, snap.revision)
    run(base, T0 + timedelta(days=1))
    # 기록 후 스냅샷 갱신이 반영되지 않은 상황(재실행)을 흉내: 같은 변경은 다시 기록되지 않는다
    snap.snapshot, snap.snapshot_hash, snap.revision = saved
    base.flush()
    rep = run(base, T0 + timedelta(days=2))
    assert rep.duplicates_skipped == 1 and len(changes(base, "9001")) == 1


def test_attachment_added_removed_content_and_unreadable(base):
    n = nid(base, "9002")
    upsert_attachment(base, notice_id=n, filename="공고문.pdf", file_type="pdf", source_url="u2", download_status="ok",
                      sha256="d" * 64, size_bytes=1, storage_path="attachments/x.pdf")
    upsert_attachment(base, notice_id=n, filename="신청서.hwpx", file_type="hwpx",
                      source_url="http://localhost:8100/files/9002/신청서.hwpx", download_status="ok",
                      sha256="e" * 64, size_bytes=1, storage_path="attachments/y.hwpx")
    base.flush()
    run(base, T0 + timedelta(days=1))  # 파싱 대기(pending)는 분석 불가로 보지 않음
    [c] = changes(base, "9002")
    a = c.changes[0]
    assert a["field"] == "attachments" and a["after"]["added"] == ["공고문.pdf"]
    assert a["after"]["content_changed"] == ["신청서.hwpx"] and a["after"]["unreadable"] == [] and c.verified
    base.execute(update(Attachment).where(Attachment.notice_id == n, Attachment.filename == "공고문.pdf")
                 .values(parse_status="failed", parse_error="damaged", parser_version="t", parsed_at=T0))
    base.execute(update(Attachment).where(Attachment.notice_id == n, Attachment.filename == "신청서.hwpx")
                 .values(parse_status="ok", extracted_text="t", parser_version="t", parsed_at=T0))
    base.flush()
    run(base, T0 + timedelta(days=2))
    last = changes(base, "9002")[-1]
    assert last.changes[0]["after"]["unreadable"] == ["공고문.pdf"] and not last.verified  # 확인 필요
    base.execute(Attachment.__table__.delete().where(Attachment.notice_id == n, Attachment.filename == "공고문.pdf"))
    base.flush()
    run(base, T0 + timedelta(days=3))
    assert changes(base, "9002")[-1].changes[0]["after"]["removed"] == ["공고문.pdf"]


def test_capacity_numbers_and_cancellation(base):
    set_meta(base, "9001", capacity="선착순 40명")
    run(base, T0 + timedelta(days=1))  # 없던 값 → 값: 변경
    set_meta(base, "9001", capacity="선착순 40 명")  # 숫자 같음
    run(base, T0 + timedelta(days=2))
    set_meta(base, "9001", capacity="선착순 60명")
    run(base, T0 + timedelta(days=3))
    caps = [c.changes[0]["summary"] for c in changes(base, "9001")]
    assert caps == ["모집 인원 미기재 → 선착순 40명", "모집 인원 선착순 40명 → 선착순 60명"]
    base.execute(update(Notice).where(Notice.source_id == "9001")
                 .values(body_text="부득이하게 본 행사가 취소되었습니다.", content_hash="f" * 64))
    base.flush()
    resnapshot(base, "9001")
    run(base, T0 + timedelta(days=4))
    last = changes(base, "9001")[-1]
    assert last.changes[0]["field"] == "cancellation" and last.verified


def test_title_and_method_changes_are_not_detected(base):
    base.execute(update(Notice).where(Notice.source_id == "9001").values(title="[가상][마감연장] AI 공모전",
                                                                        content_hash="a" * 64))
    base.flush()
    resnapshot(base, "9001")
    set_meta(base, "9001", apply_method="방문 접수", summary="다른 요약")
    run(base, T0 + timedelta(days=1))
    assert changes(base, "9001") == []


def test_missing_baseline_after_previous_detection_stops_instead_of_flooding(db):
    add_notice(db, "9001", "[가상] AI 공모전")
    db.add(RefreshRun(trigger="manual", live=False, status="ok", started_at=T0 - timedelta(hours=1), finished_at=T0,
                      steps={"detect": {"status": "ok", "snapshots_after": 30}}))
    db.flush()
    with pytest.raises(DetectStateError):
        run(db, T0)
    assert changes(db) == [] and db.execute(select(func.count()).select_from(NoticeSnapshot)).scalar_one() == 0
