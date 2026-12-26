"""PDF 파서 테스트(DB 불필요)."""

from __future__ import annotations

import io
import re

import pytest
from pypdf import PdfReader, PdfWriter

from backend.parser.base import ParseLimits
from backend.parser.pdf import parse_pdf
from backend.tests.parser.conftest import FILES, expected_text, make_pdf, norm_lines, real_files

CORRUPTED = FILES / "1009" / "지원기준.pdf"
NORMAL = [p for p in real_files("pdf") if p != CORRUPTED]


def test_seven_normal_pdfs_exist():
    assert len(NORMAL) == 7


@pytest.mark.parametrize("path", NORMAL, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_normal_pdf_extracts_every_line_exactly(path):
    r = parse_pdf(path.read_bytes())
    assert r.status == "ok" and r.reasons == [] and r.parser_version.startswith("pdf:pypdf-")
    expected = norm_lines(expected_text(path.parent.name, path.name))
    got = norm_lines(r.text)
    assert got == expected  # 한글 띄어쓰기 포함 줄 단위로 누락·추가 없음
    assert "[가상 문서]" in r.text and "■" in r.text


def test_corrupted_pdf_is_not_treated_as_normal():
    r = parse_pdf(CORRUPTED.read_bytes())
    assert r.status in ("partial", "failed")
    assert "damaged:eof_marker_missing" in r.reasons and "damaged:startxref_missing" in r.reasons
    original = {ln.replace(" ", "") for ln in norm_lines(expected_text("1009", "지원기준.pdf"))}
    for ln in norm_lines(r.text or ""):  # 텍스트가 나오더라도 원문에 실제로 있는 줄만(생성·추정 없음)
        assert ln.replace(" ", "") in original
    # 사전 검증 결과: pypdf는 이 파일을 열지 못해 텍스트가 전혀 나오지 않는다 → failed
    assert r.status == "failed" and r.text is None
    assert any(x.startswith("open_failed") for x in r.reasons)


def test_recovered_pdf_is_partial_not_ok():
    """startxref 위치가 틀린 파일: pypdf가 복구해 텍스트를 읽지만 정상 문서로 판정하지 않는다."""
    data = re.sub(rb"startxref\n(\d+)", b"startxref\n12345", NORMAL[0].read_bytes())
    r = parse_pdf(data)
    assert r.status == "partial"
    assert any(x.startswith("damaged:strict_read_failed") for x in r.reasons)
    assert any(x.startswith("damaged:reader_warning") for x in r.reasons)
    assert norm_lines(r.text) == norm_lines(expected_text(NORMAL[0].parent.name, NORMAL[0].name))


def test_missing_eof_marker_is_failed_by_pypdf():
    """%%EOF만 빠져도 pypdf는 열지 못한다(1009와 같은 유형) → 텍스트 없이 failed."""
    data = NORMAL[0].read_bytes().rstrip()
    r = parse_pdf(data[: -len(b"%%EOF")])
    assert r.status == "failed" and r.text is None and "damaged:eof_marker_missing" in r.reasons


def test_damaged_content_stream_is_not_ok():
    data = NORMAL[0].read_bytes()
    start = re.search(rb"stream\r?\n", data).end()  # 첫 스트림 = 1쪽 본문 내용
    b = bytearray(data)
    for j in range(start + 20, start + 60):
        b[j] ^= 0xFF
    r = parse_pdf(bytes(b))
    assert r.status == "failed" and r.text is None
    assert any("decompress" in x for x in r.reasons)


def test_page_without_text_layer_makes_partial():
    r = parse_pdf(make_pdf(["Page one text", ""]))
    assert r.status == "partial" and r.text == "Page one text" and "pages_without_text:1/2" in r.reasons


def test_no_text_layer_is_failed():
    r = parse_pdf(make_pdf(["", ""]))
    assert r.status == "failed" and r.text is None and r.reasons == ["no_text_layer"]


def test_encrypted_pdf_is_failed():
    r = parse_pdf(make_pdf(["secret"], encrypt=True))
    assert r.status == "failed" and "encrypted" in r.reasons and r.text is None


def test_page_limit():
    r = parse_pdf(make_pdf(["a", "b", "c"]), ParseLimits(max_pdf_pages=2))
    assert r.status == "failed" and r.reasons == ["too_many_pages:3"]


def test_file_size_limit_and_not_a_pdf():
    assert parse_pdf(b"%PDF-" + b"x" * 100, ParseLimits(max_file_bytes=50)).reasons == ["file_too_large:105"]
    assert parse_pdf(b"PK\x03\x04 not a pdf").reasons == ["not_a_pdf"]


def test_text_truncation_is_partial():
    r = parse_pdf(NORMAL[0].read_bytes(), ParseLimits(max_text_chars=40))
    assert r.status == "partial" and len(r.text) <= 40 and "text_truncated:40" in r.reasons


def test_javascript_in_pdf_is_ignored():
    from pypdf.generic import DictionaryObject, NameObject, TextStringObject

    w = PdfWriter(clone_from=PdfReader(io.BytesIO(NORMAL[0].read_bytes())))
    w._root_object[NameObject("/OpenAction")] = DictionaryObject({
        NameObject("/S"): NameObject("/JavaScript"), NameObject("/JS"): TextStringObject("app.alert('never');")})
    buf = io.BytesIO()
    w.write(buf)
    assert b"/JavaScript" in buf.getvalue()
    r = parse_pdf(buf.getvalue())
    assert r.status == "ok" and "app.alert" not in r.text
    assert norm_lines(r.text) == norm_lines(expected_text(NORMAL[0].parent.name, NORMAL[0].name))
