"""스키마 제약조건 테스트(테스트 DB, 트랜잭션 후 되돌림)."""

from datetime import date, datetime, time, timedelta, timezone

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from backend.db.hashing import analysis_input, analysis_input_hash, sha256_bytes
from backend.db.models import Attachment, CrawlRun, Notice, NoticeMeta, Source
from backend.db.repository import deadline_at

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 28, 10, 0, tzinfo=KST)


def notice(**kw):
    base = dict(source="mock_site", source_id="1001", url="http://localhost:8100/notices/1001", title="[가상] t",
                body_html="<p>b</p>", body_text="b", content_hash="a" * 64,
                first_seen_at=NOW, last_seen_at=NOW, last_changed_at=NOW)
    base.update(kw)
    return Notice(**base)


def meta(notice_id, **kw):
    snap = analysis_input("a" * 64, [])
    base = dict(notice_id=notice_id, category="공모전", apply_type="period", apply_end_date=date(2027, 1, 9),
                apply_end_time=time(17, 0), apply_end_time_specified=True,
                apply_end_at=deadline_at(date(2027, 1, 9), time(17, 0)), extraction_status="ok", extractor="rule",
                analysis_input=snap, analysis_input_hash=analysis_input_hash(snap))
    base.update(kw)
    return NoticeMeta(**base)


def expect_violation(db, *objs):
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.add_all(objs)
            db.flush()


def test_seed_source(db):
    s = db.get(Source, "mock_site")
    assert s is not None and s.is_mock is True


def test_session_timezone(db):
    assert db.execute(text("SHOW timezone")).scalar_one() == "Asia/Seoul"


def test_unique_source_and_source_id(db):
    db.add(notice()); db.flush()
    expect_violation(db, notice(url="http://other"))


def test_unknown_source_rejected(db):
    expect_violation(db, notice(source="nope"))


def test_source_delete_restricted_when_referenced(db):
    db.add(notice()); db.flush()
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(text("DELETE FROM sources WHERE code='mock_site'"))


def test_cascade_delete_notice(db):
    n = notice(); db.add(n); db.flush()
    db.add(Attachment(notice_id=n.id, filename="a.pdf", file_type="pdf", source_url="u",
                      download_status="ok", sha256=sha256_bytes(b"x")))
    db.add(meta(n.id)); db.flush()
    db.execute(text("DELETE FROM notices WHERE id=:i"), {"i": n.id})
    assert db.execute(text("SELECT count(*) FROM attachments WHERE notice_id=:i"), {"i": n.id}).scalar_one() == 0
    assert db.execute(text("SELECT count(*) FROM notice_meta WHERE notice_id=:i"), {"i": n.id}).scalar_one() == 0


@pytest.mark.parametrize("bad", [
    dict(content_hash="XYZ"),
    dict(last_seen_at=NOW - timedelta(days=1)),
])
def test_notice_checks(db, bad):
    expect_violation(db, notice(**bad))


@pytest.mark.parametrize("bad", [
    dict(file_type="docx"),
    dict(download_status="done"),
    dict(parse_status="weird"),
    dict(download_status="ok", sha256=None),          # 다운로드 성공인데 해시 없음
    dict(sha256="ABC"),
    dict(size_bytes=-1),
])
def test_attachment_checks(db, bad):
    n = notice(); db.add(n); db.flush()
    kw = dict(notice_id=n.id, filename="a.pdf", file_type="pdf", source_url="u", download_status="pending")
    kw.update(bad)
    expect_violation(db, Attachment(**kw))


def test_attachment_unique_per_notice(db):
    n = notice(); db.add(n); db.flush()
    db.add(Attachment(notice_id=n.id, filename="a.pdf", file_type="pdf", source_url="u")); db.flush()
    expect_violation(db, Attachment(notice_id=n.id, filename="a.pdf", file_type="pdf", source_url="u2"))


@pytest.mark.parametrize("bad", [
    dict(category="잡담"),
    dict(apply_type="soon"),
    dict(apply_start_date=date(2027, 2, 1)),                              # 시작 > 마감
    dict(apply_end_time=None),                                            # 시각 명시=True인데 시각 없음
    dict(apply_end_time_specified=False),                                 # 시각 있는데 명시=False
    dict(apply_end_at=None),                                              # 마감일 있는데 계산 시점 없음
    dict(apply_start_time=time(9, 0)),                                    # 시작일 없이 시작 시각
    dict(eligibility_source="guess"),
    dict(extraction_status="maybe"),
    dict(analysis_input_hash="nothex"),
])
def test_meta_checks(db, bad):
    n = notice(); db.add(n); db.flush()
    expect_violation(db, meta(n.id, **bad))


def test_deadline_without_time_is_end_of_day_kst(db):
    n = notice(); db.add(n); db.flush()
    end = date(2027, 1, 15)
    db.add(meta(n.id, apply_end_date=end, apply_end_time=None, apply_end_time_specified=False,
                apply_end_at=deadline_at(end, None)))
    db.flush()
    utc = db.execute(text("SELECT apply_end_at AT TIME ZONE 'UTC' FROM notice_meta WHERE notice_id=:i"),
                     {"i": n.id}).scalar_one()
    assert utc == datetime(2027, 1, 15, 14, 59, 59)                       # 23:59:59 +09:00
    m = db.get(NoticeMeta, n.id)
    assert m.apply_end_time_specified is False and m.apply_end_time is None


def test_deadline_with_time_preserved(db):
    n = notice(); db.add(n); db.flush()
    db.add(meta(n.id)); db.flush()
    utc = db.execute(text("SELECT apply_end_at AT TIME ZONE 'UTC' FROM notice_meta WHERE notice_id=:i"),
                     {"i": n.id}).scalar_one()
    assert utc == datetime(2027, 1, 9, 8, 0)                              # 17:00 +09:00


@pytest.mark.parametrize("bad", [
    dict(status="done"),
    dict(status="succeeded", finished_at=None),
    dict(status="failed", finished_at=NOW - timedelta(hours=1)),
    dict(notices_new=-1),
])
def test_crawl_run_checks(db, bad):
    kw = dict(source="mock_site", started_at=NOW, status="running")
    kw.update(bad)
    expect_violation(db, CrawlRun(**kw))


def test_crawl_run_ok(db):
    r = CrawlRun(source="mock_site", started_at=NOW, finished_at=NOW + timedelta(minutes=1), status="succeeded",
                 notices_new=30, errors=[])
    db.add(r); db.flush()
    assert db.execute(select(CrawlRun.notices_new).where(CrawlRun.id == r.id)).scalar_one() == 30
