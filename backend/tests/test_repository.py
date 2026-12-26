"""저장 헬퍼·오래된 분석 판단·출처 필터 테스트(테스트 DB)."""

from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from backend import config
from backend.db.hashing import analysis_input_hash, sha256_bytes
from backend.db.models import Attachment, Notice, NoticeMeta, Source
from backend.db.repository import (current_analysis_input, deadline_at, listed_notices, meta_staleness,
                                   upsert_attachment, upsert_notice)

KST = timezone(timedelta(hours=9))
T0 = datetime(2026, 12, 28, 9, 0, tzinfo=KST)


def _notice(db, source_id="1001", body="<p>본문</p>", now=T0, source="mock_site"):
    return upsert_notice(db, source=source, source_id=source_id, url=f"http://localhost:8100/notices/{source_id}",
                         title="[가상] 제목", body_html=body, body_text="본문", posted_at=date(2026, 12, 1), now=now)


def _att(db, nid, name="a.pdf", content=b"A", status="ok"):
    return upsert_attachment(db, notice_id=nid, filename=name, file_type=name.rsplit(".", 1)[1],
                             source_url=f"http://localhost:8100/files/{nid}/{name}", download_status=status,
                             sha256=sha256_bytes(content) if status == "ok" else None,
                             size_bytes=len(content) if status == "ok" else None)


def _analyze(db, nid):
    snap = current_analysis_input(db, nid)
    db.merge(NoticeMeta(notice_id=nid, category="공모전", apply_type="period", apply_end_date=date(2027, 1, 9),
                        apply_end_time=None, apply_end_time_specified=False,
                        apply_end_at=deadline_at(date(2027, 1, 9), None), extraction_status="ok", extractor="test",
                        analysis_input=snap, analysis_input_hash=analysis_input_hash(snap)))
    db.flush()


# ───────── 공지 upsert ─────────
def test_upsert_notice_created_unchanged_changed(db):
    r1 = _notice(db)
    assert r1.outcome == "created"
    r2 = _notice(db, now=T0 + timedelta(hours=1))
    assert (r2.id, r2.outcome) == (r1.id, "unchanged")
    n = db.get(Notice, r1.id)
    assert n.last_seen_at == T0 + timedelta(hours=1) and n.last_changed_at == T0
    r3 = _notice(db, body="<p>본문 수정</p>", now=T0 + timedelta(hours=2))
    assert (r3.id, r3.outcome) == (r1.id, "changed")
    db.refresh(n)
    assert n.last_changed_at == T0 + timedelta(hours=2) and n.body_html == "<p>본문 수정</p>"
    assert db.execute(text("SELECT count(*) FROM notices WHERE source='mock_site' AND source_id='1001'")
                      ).scalar_one() == 1


# ───────── 첨부 upsert: 같은 이름·URL이라도 내용 변경 감지 ─────────
def test_attachment_content_change_detected_and_parse_reset(db):
    nid = _notice(db).id
    aid = _att(db, nid, content=b"v1").id
    db.execute(text("UPDATE attachments SET parse_status='ok', extracted_text='x', parser_version='pdf:test/r1', "
                    "parsed_at=now() WHERE id=:i"), {"i": aid})
    assert _att(db, nid, content=b"v1").outcome == "unchanged"
    r = _att(db, nid, content=b"v2")
    assert r.outcome == "changed" and r.id == aid
    a = db.get(Attachment, aid)
    db.refresh(a)
    assert a.sha256 == sha256_bytes(b"v2") and a.parse_status == "pending" and a.extracted_text is None
    assert a.parser_version is None and a.parsed_at is None


# ───────── 오래된 분석 판단 ─────────
def test_staleness_lifecycle(db):
    nid = _notice(db).id
    _att(db, nid, "a.pdf", b"A")
    _att(db, nid, "b.hwpx", b"B")
    assert meta_staleness(db, nid) == ["no_meta"]
    _analyze(db, nid)
    assert meta_staleness(db, nid) == []

    _att(db, nid, "a.pdf", b"A2")                                   # 같은 이름·URL, 내용만 변경
    assert meta_staleness(db, nid) == ["attachment_content_changed:a.pdf"]
    _analyze(db, nid)

    _att(db, nid, "b.hwpx", status="failed")                        # 다운로드 실패
    assert meta_staleness(db, nid) == ["attachment_download_status_changed:b.hwpx:ok->failed"]
    _analyze(db, nid)

    _att(db, nid, "c.pdf", b"C")                                    # 첨부 추가
    assert meta_staleness(db, nid) == ["attachment_added:c.pdf"]
    _analyze(db, nid)

    db.execute(text("DELETE FROM attachments WHERE notice_id=:n AND filename='c.pdf'"), {"n": nid})
    assert meta_staleness(db, nid) == ["attachment_removed:c.pdf"]   # 첨부 삭제
    _analyze(db, nid)

    _notice(db, body="<p>마감 연장</p>", now=T0 + timedelta(days=1))  # 공지 본문 변경
    assert meta_staleness(db, nid) == ["notice_changed"]


def test_analysis_hash_independent_of_insert_order(db):
    n1 = _notice(db, "2001").id
    _att(db, n1, "a.pdf", b"A"); _att(db, n1, "b.hwpx", b"B")
    n2 = _notice(db, "2002").id
    _att(db, n2, "b.hwpx", b"B"); _att(db, n2, "a.pdf", b"A")
    s1, s2 = current_analysis_input(db, n1), current_analysis_input(db, n2)
    # URL에 공지 번호가 들어가므로 URL을 제외한 순서만 비교
    assert [a["filename"] for a in s1["attachments"]] == [a["filename"] for a in s2["attachments"]] == ["a.pdf",
                                                                                                      "b.hwpx"]


# ───────── 출처 필터(ENABLED_SOURCES) ─────────
def test_listed_notices_filters_by_enabled_sources(db):
    db.add(Source(code="other_src", name="다른 출처", base_url="http://other", is_mock=False)); db.flush()
    _notice(db, "1", source="mock_site")
    _notice(db, "2", source="other_src")
    assert {n.source for n in listed_notices(db, ["mock_site"])} == {"mock_site"}
    assert {n.source for n in listed_notices(db, ["mock_site", "other_src"])} == {"mock_site", "other_src"}
    with pytest.raises(ValueError):
        listed_notices(db, [])


def test_enabled_sources_config(monkeypatch):
    monkeypatch.setenv("ENABLED_SOURCES", " mock_site , jbnu ")
    assert config.enabled_sources() == ["mock_site", "jbnu"]
    monkeypatch.setenv("ENABLED_SOURCES", " , ")
    with pytest.raises(RuntimeError):
        config.enabled_sources()
