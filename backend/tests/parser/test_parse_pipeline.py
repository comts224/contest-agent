"""문서 파싱 실행 통합 테스트(테스트 DB). 실제 가상 첨부 14개를 저장소에 넣고 파싱한다."""

from __future__ import annotations

import re
import shutil

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from backend.collector.sanitize import EMAIL_MASK, EMAIL_RE, PHONE_MASK, PHONE_RES, scrub_text
from backend.collector.storage import AttachmentStore
from backend.db import hashing
from backend.db.models import Attachment, Notice, NoticeMeta
from backend.db.repository import current_analysis_input, meta_staleness, upsert_attachment, upsert_notice
from backend.parser.base import ParseLimits, parser_version
from backend.parser.pipeline import parse_attachments
from backend.tests.parser.conftest import FILES, expected_text, norm_lines, real_files, source_notice
from backend.tests.parser.targets import crash_target, slow_target

pytestmark = pytest.mark.usefixtures("migrated")
BROKEN = ("1009", "지원기준.pdf")


@pytest.fixture
def store(tmp_path):
    return AttachmentStore(tmp_path / "storage")


def _put(s, store, notice_id: str, path, filename=None, file_type=None):
    """수집기와 같은 방식(SHA-256 이름)으로 저장소에 넣고 첨부 행을 만든다."""
    data = path.read_bytes()
    sha = hashing.sha256_bytes(data)
    store.dir.mkdir(parents=True, exist_ok=True)
    rel = f"attachments/{sha}{store.extension(filename or path.name)}"
    (store.root / rel).write_bytes(data)
    res = upsert_notice(s, source="mock_site", source_id=notice_id, url=f"http://localhost:8100/notices/{notice_id}",
                        title=f"[가상] 공지 {notice_id}", body_html="<p>본문</p>", body_text="본문")
    filename = filename or path.name
    upsert_attachment(s, notice_id=res.id, filename=filename, file_type=file_type or path.suffix.lstrip("."),
                      source_url=f"http://localhost:8100/files/{notice_id}/{filename}", download_status="ok",
                      sha256=sha, size_bytes=len(data), storage_path=rel)
    return res.id


@pytest.fixture
def seeded(session_factory, store):
    with session_factory() as s:
        for p in real_files("pdf") + real_files("hwpx"):
            _put(s, store, p.parent.name, p)
        s.commit()
    return store


def rows(s):
    q = select(Notice.source_id, Attachment).join(Notice, Notice.id == Attachment.notice_id)
    return {(sid, a.filename): a for sid, a in s.execute(q)}


def parse(session_factory, store, **kw):
    kw.setdefault("isolate", False)
    return parse_attachments(session_factory, store.root, **kw)


# ---- 최초 파싱 ----------------------------------------------------------------------------------------

def test_initial_parse_13_ok_and_broken_pdf_failed(session_factory, seeded):
    report = parse(session_factory, seeded, isolate=True)  # 실제 실행과 같이 파일마다 별도 프로세스
    assert (report.selected, report.ok, report.partial, report.failed, report.unsupported) == (14, 13, 0, 1, 0)
    with session_factory() as s:
        r = rows(s)
        for key, a in r.items():
            assert a.parsed_at is not None and a.parser_version == parser_version(a.file_type)
            if key == BROKEN:
                assert a.parse_status == "failed" and a.extracted_text is None
                assert "damaged:eof_marker_missing" in a.parse_error and "open_failed" in a.parse_error
            else:
                assert a.parse_status == "ok" and a.parse_error is None and a.extracted_text
        assert sum(a.file_type == "pdf" and a.parse_status == "ok" for a in r.values()) == 7
        assert sum(a.file_type == "hwpx" and a.parse_status == "ok" for a in r.values()) == 6


def test_extracted_text_matches_document_without_missing_lines(session_factory, seeded):
    parse(session_factory, seeded)
    with session_factory() as s:
        for (sid, fn), a in rows(s).items():
            if a.parse_status != "ok":
                continue
            expected = norm_lines(scrub_text(expected_text(sid, fn)))  # 원문(개인정보 제거 후)
            assert norm_lines(a.extracted_text) == expected, (sid, fn)
            assert re.search(r"[가-힣]{2,}", a.extracted_text)


def test_eligibility_and_document_phrases_present(session_factory, seeded):
    """첨부에만 있는 자격·제출 서류 문구가 실제 추출 텍스트에 있다(기대값은 테스트에서만 읽음)."""
    parse(session_factory, seeded)
    checked = 0
    with session_factory() as s:
        r = rows(s)
        from tools.mock_data import source

        for n in source.NOTICES:
            for att in n.get("attachments", []):
                key = (str(n["id"]), att["filename"])
                phrases = ([*n["eligibility"]] if "eligibility" in att.get("contains", []) else []) + \
                          ([*n["documents"]] if "documents" in att.get("contains", []) else [])
                if not phrases:
                    continue
                a = r[key]
                if key == BROKEN:  # 손상 문서: 자격·서류 문구를 만들어 내지 않는다
                    assert a.extracted_text is None
                    continue
                flat = a.extracted_text.replace(" ", "")
                for ph in phrases:
                    assert scrub_text(ph).replace(" ", "") in flat, (key, ph)
                    checked += 1
    assert checked >= 10


def test_personal_info_removed_from_actual_extracted_text(session_factory, seeded):
    parse(session_factory, seeded)
    with session_factory() as s:
        r = rows(s)
    texts = {k: a.extracted_text for k, a in r.items() if a.extracted_text is not None}
    # 텍스트가 없는 손상 파일은 '연락처 치환 성공'으로 세지 않는다.
    assert BROKEN not in texts and len(texts) == 13
    for k, t in texts.items():
        assert not EMAIL_RE.search(t) and not any(rx.search(t) for rx in PHONE_RES), k
        assert "example.com" not in t
        assert EMAIL_MASK in t and PHONE_MASK in t, k  # 원문 14개 모두 연락처가 있음
    # 원본 파일에는 실제로 연락처가 있었음을 확인(치환이 실제로 일어났다는 근거)
    assert all("@example.com" in expected_text(*k) for k in texts)


# ---- 재실행 · 재파싱 옵션 --------------------------------------------------------------------------------

def test_rerun_does_not_reparse(session_factory, seeded):
    parse(session_factory, seeded)
    with session_factory() as s:
        before = {k: a.parsed_at for k, a in rows(s).items()}
    report = parse(session_factory, seeded)
    assert report.selected == 0
    with session_factory() as s:
        assert {k: a.parsed_at for k, a in rows(s).items()} == before


def test_changed_attachment_is_reparsed_alone(session_factory, seeded):
    parse(session_factory, seeded)
    replacement = FILES / "1015" / "참가신청서.hwpx"
    with session_factory() as s:
        _put(s, seeded, "1001", replacement, filename="참가신청서.hwpx")  # 같은 이름·URL, 내용만 변경
        s.commit()
        a = rows(s)[("1001", "참가신청서.hwpx")]
        assert a.parse_status == "pending" and a.parser_version is None
    report = parse(session_factory, seeded)
    assert report.selected == 1 and report.ok == 1
    with session_factory() as s:
        a = rows(s)[("1001", "참가신청서.hwpx")]
        assert norm_lines(a.extracted_text) == norm_lines(scrub_text(expected_text("1015", "참가신청서.hwpx")))


def test_integrity_mismatch_and_missing_file_are_not_parsed(session_factory, seeded):
    with session_factory() as s:
        r = rows(s)
        tampered = seeded.root / r[("1001", "공고문.pdf")].storage_path
        removed = seeded.root / r[("1005", "공고문.pdf")].storage_path
    original = tampered.read_bytes()
    tampered.write_bytes(original + b"tampered")
    removed.unlink()
    parse(session_factory, seeded)
    with session_factory() as s:
        r = rows(s)
        a, b = r[("1001", "공고문.pdf")], r[("1005", "공고문.pdf")]
        assert (a.parse_status, a.parse_error, a.extracted_text) == ("failed", "integrity_mismatch", None)
        assert (b.parse_status, b.parse_error, b.extracted_text) == ("failed", "file_missing", None)
    # 기본 실행은 failed를 다시 시도하지 않고, --retry-failed에서만 다시 파싱한다.
    tampered.write_bytes(original)
    assert parse(session_factory, seeded).selected == 0
    report = parse(session_factory, seeded, retry_failed=True)
    assert report.selected == 3  # 위 2개 + 손상 PDF
    with session_factory() as s:
        assert rows(s)[("1001", "공고문.pdf")].parse_status == "ok"
        assert rows(s)[BROKEN].parse_status == "failed"  # 다시 시도해도 추정하지 않음


def test_unsafe_storage_path_rejected(session_factory, seeded):
    with session_factory() as s:
        a = rows(s)[("1001", "공고문.pdf")]
        outside = seeded.root.parent / "outside.pdf"
        shutil.copy(FILES / "1001" / "공고문.pdf", outside)
        a.storage_path = "../outside.pdf"
        s.commit()
    parse(session_factory, seeded)
    with session_factory() as s:
        a = rows(s)[("1001", "공고문.pdf")]
        assert a.parse_status == "failed" and a.parse_error == "unsafe_storage_path"


def test_retry_partial_option(session_factory, store, tmp_path):
    recovered = tmp_path / "recovered.pdf"
    data = (FILES / "1001" / "공고문.pdf").read_bytes()
    recovered.write_bytes(re.sub(rb"startxref\n(\d+)", b"startxref\n12345", data))
    with session_factory() as s:
        _put(s, store, "1001", recovered, filename="복구문서.pdf")
        s.commit()
    assert parse(session_factory, store).partial == 1
    with session_factory() as s:
        a = rows(s)[("1001", "복구문서.pdf")]
        assert a.parse_status == "partial" and "damaged:strict_read_failed" in a.parse_error and a.extracted_text
    assert parse(session_factory, store).selected == 0
    assert parse(session_factory, store, retry_failed=True).selected == 0
    assert parse(session_factory, store, retry_partial=True).selected == 1


def test_outdated_and_all_options(session_factory, seeded):
    parse(session_factory, seeded)
    with session_factory() as s:
        s.execute(text("UPDATE attachments SET parser_version = 'pdf:pypdf-0.0/r0' WHERE filename = '공고문.pdf'"))
        s.commit()
    assert parse(session_factory, seeded).selected == 0
    report = parse(session_factory, seeded, outdated=True)
    assert report.selected == 2
    with session_factory() as s:
        assert all(a.parser_version == parser_version("pdf") for k, a in rows(s).items() if k[1] == "공고문.pdf")
    assert parse(session_factory, seeded, all_=True).selected == 14


def test_hwp_and_other_types_unsupported(session_factory, store, tmp_path):
    hwp, txt = tmp_path / "양식.hwp", tmp_path / "안내.txt"
    hwp.write_bytes(b"\xd0\xcf\x11\xe0 fake hwp")
    txt.write_bytes("안내".encode())
    with session_factory() as s:
        _put(s, store, "1003", hwp, file_type="hwp")
        _put(s, store, "1003", txt, file_type="other")
        s.commit()
    report = parse(session_factory, store)
    assert report.unsupported == 2
    with session_factory() as s:
        r = rows(s)
        assert (r[("1003", "양식.hwp")].parse_status, r[("1003", "양식.hwp")].parse_error) == \
            ("unsupported", "hwp_not_supported")
        assert r[("1003", "안내.txt")].parse_error == "unsupported_type:other"
        assert all(a.extracted_text is None for a in r.values())


# ---- 별도 프로세스 제한 시간 --------------------------------------------------------------------------

def test_timeout_and_crash_in_isolated_process(session_factory, store):
    with session_factory() as s:
        _put(s, store, "1001", FILES / "1001" / "공고문.pdf")
        s.commit()
    report = parse(session_factory, store, isolate=True, child_target=slow_target,
                   limits=ParseLimits(timeout_seconds=2))
    assert report.failed == 1
    with session_factory() as s:
        a = rows(s)[("1001", "공고문.pdf")]
        assert a.parse_status == "failed" and a.parse_error == "timeout:2s"
    report = parse(session_factory, store, isolate=True, child_target=crash_target, retry_failed=True)
    with session_factory() as s:
        assert rows(s)[("1001", "공고문.pdf")].parse_error == "parser_crashed(exitcode=3)"


# ---- 오래된 분석 판정 · 제약 조건 -------------------------------------------------------------------------

def test_reparse_changes_make_analysis_stale_only_when_text_changes(session_factory, seeded):
    parse(session_factory, seeded)
    with session_factory() as s:
        nid = s.execute(select(Notice.id).where(Notice.source_id == "1001")).scalar_one()
        snap = current_analysis_input(s, nid)
        s.add(NoticeMeta(notice_id=nid, category="공모전", apply_type="unknown", apply_end_time_specified=False,
                         extraction_status="ok", extractor="test", analysis_input=snap,
                         analysis_input_hash=hashing.analysis_input_hash(snap)))
        s.commit()
    parse(session_factory, seeded, all_=True)  # 같은 파서로 다시 파싱: 텍스트 동일 → 최신 유지
    with session_factory() as s:
        assert meta_staleness(s, nid) == []
        a = rows(s)[("1001", "공고문.pdf")]
        a.extracted_text = a.extracted_text + "\n추가된 줄"  # 파서 개선으로 텍스트가 달라진 상황
        s.commit()
        assert meta_staleness(s, nid) == ["attachment_text_changed:공고문.pdf"]


@pytest.mark.parametrize("values", [
    dict(parse_status="ok", extracted_text=None, parser_version="v", parsed_at="now"),
    dict(parse_status="ok", extracted_text="t", parser_version=None, parsed_at="now"),
    dict(parse_status="ok", extracted_text="t", parser_version="v", parsed_at="now", parse_error="x"),
    dict(parse_status="partial", extracted_text="t", parser_version="v", parsed_at="now", parse_error=None),
    dict(parse_status="failed", extracted_text="t", parser_version="v", parsed_at="now", parse_error="x"),
    dict(parse_status="unsupported", extracted_text=None, parser_version="v", parsed_at="now", parse_error=None),
    dict(parse_status="pending", extracted_text=None, parser_version="v", parsed_at=None),
])
def test_parse_result_check_constraints(session_factory, store, values):
    with session_factory() as s:
        _put(s, store, "1001", FILES / "1001" / "공고문.pdf")
        s.commit()
        a = rows(s)[("1001", "공고문.pdf")]
        sets = ", ".join(f"{k} = now()" if v == "now" else f"{k} = :{k}" for k, v in values.items())
        params = {k: v for k, v in values.items() if v != "now"}
        with pytest.raises(IntegrityError):
            s.execute(text(f"UPDATE attachments SET {sets} WHERE id = :id"), {**params, "id": a.id})
            s.flush()
        s.rollback()
