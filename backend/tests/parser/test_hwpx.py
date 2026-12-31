"""HWPX 파서 테스트(DB 불필요). 표·보안 사례는 테스트에서 만든 파일로 검증한다(가상 첨부는 변경하지 않음)."""

from __future__ import annotations

import io
import zipfile

import pytest

from backend.parser.base import ParseLimits
from backend.parser.hwpx import parse_hwpx
from backend.tests.parser.conftest import (expected_text, make_hwpx, norm_lines, para, real_files, section,
                                           set_encrypted_flag, table)

S0, S1 = "Contents/section0.xml", "Contents/section1.xml"


def test_six_real_hwpx_exist():
    assert len(real_files("hwpx")) == 6


@pytest.mark.parametrize("path", real_files("hwpx"), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_real_hwpx_extracts_every_line_exactly(path):
    r = parse_hwpx(path.read_bytes())
    assert r.status == "ok" and r.reasons == [] and r.parser_version == "hwpx:r2"
    assert norm_lines(r.text) == norm_lines(expected_text(path.parent.name, path.name))


def test_paragraphs_line_breaks_and_tables():
    body = (para("제목 문단")
            + '<hp:p><hp:run><hp:t>첫 줄<hp:lineBreak/>둘째 줄</hp:t></hp:run></hp:p>'
            + table([[para("구분"), para("내용")],
                     [para("자격"), para("재학생") + para("3학년 이상")],
                     [para("서류"), table([[para("신청서")], [para("성적증명서")]])]])
            + para("표 다음 문단"))
    r = parse_hwpx(make_hwpx({S0: section(body)}))
    assert r.status == "ok"
    assert r.text.splitlines() == [
        "제목 문단", "첫 줄", "둘째 줄",
        # 한 칸에 문단이 여럿이면 ' / '로 잇고, 표 안의 표는 표시만 남기고 바깥 표 다음에 행 구조 그대로 쓴다
        "[표]", "구분 | 내용", "자격 | 재학생 / 3학년 이상", "서류 | [안쪽 표 1]",
        "[안쪽 표 1]", "[표]", "신청서", "성적증명서",
        "표 다음 문단",
    ]


def test_sections_follow_spine_order():
    data = make_hwpx({S0: section(para("섹션0")), S1: section(para("섹션1"))}, spine=[S1, S0])
    assert parse_hwpx(data).text.splitlines() == ["섹션1", "섹션0"]


def test_missing_section_is_partial():
    data = make_hwpx({S0: section(para("남은 내용"))}, spine=[S0, S1])
    r = parse_hwpx(data)
    assert r.status == "partial" and r.text == "남은 내용" and f"section_missing:{S1}" in r.reasons


def test_broken_section_is_partial_and_all_broken_is_failed():
    good, bad = section(para("정상 섹션")), b"<hs:sec><hp:p>"
    r = parse_hwpx(make_hwpx({S0: good, S1: bad}))
    assert r.status == "partial" and r.text == "정상 섹션"
    assert any(x.startswith(f"section_unreadable:{S1}") for x in r.reasons)
    r2 = parse_hwpx(make_hwpx({S0: bad}))
    assert r2.status == "failed" and r2.text is None and "no_readable_section" in r2.reasons


@pytest.mark.parametrize("prolog", [
    '<!DOCTYPE hs:sec [<!ENTITY boom "EXPANDED_ENTITY">]>',
    '<!DOCTYPE hs:sec [<!ENTITY ext SYSTEM "file:///C:/Windows/win.ini">]>',
    '<!DOCTYPE hs:sec SYSTEM "http://evil.example/x.dtd">',
])
def test_dtd_entities_and_external_references_rejected(prolog):
    body = para("앞") + "<hp:p><hp:run><hp:t>&boom;</hp:t></hp:run></hp:p>" if "boom" in prolog else para("앞")
    r = parse_hwpx(make_hwpx({S0: section(body, prolog)}))
    assert r.status == "failed" and r.text is None
    assert any("Forbidden" in x for x in r.reasons)


def test_scripts_preview_and_bindata_are_not_read():
    extra = {"Scripts/headerScripts": "var SECRET_SCRIPT = 1;".encode(), "Preview/PrvText.txt": "PREVIEW_ONLY".encode(),
             "BinData/image1.png": b"\x89PNG BIN_DATA"}
    r = parse_hwpx(make_hwpx({S0: section(para("본문"))}, extra=extra))
    assert r.status == "ok" and r.text == "본문"


def test_zip_bomb_suspected():
    data = make_hwpx({S0: section(para("x"))}, extra={"Contents/pad.bin": b"\0" * (2 * 1024 * 1024)})
    r = parse_hwpx(data)
    assert r.status == "failed" and r.reasons == ["zip_bomb_suspected:Contents/pad.bin"]


def test_entry_count_and_size_limits():
    data = make_hwpx({S0: section(para("x"))}, extra={f"f{i}": b"1" for i in range(5)}, compress_extra=False)
    assert parse_hwpx(data, ParseLimits(max_zip_entries=4)).reasons[0].startswith("too_many_entries")
    big = make_hwpx({S0: section(para("x" * 3000))})
    assert parse_hwpx(big, ParseLimits(max_entry_bytes=1000)).reasons[0].startswith("entry_too_large")
    assert parse_hwpx(big, ParseLimits(max_total_uncompressed=2000)).reasons == ["total_uncompressed_too_large"]
    assert parse_hwpx(big, ParseLimits(max_file_bytes=100)).reasons[0].startswith("file_too_large")


@pytest.mark.parametrize("name", ["../evil.xml", "/abs.xml", "C:/x.xml", "Contents/../../x.xml"])
def test_unsafe_entry_names_rejected(name):
    r = parse_hwpx(make_hwpx({S0: section(para("x"))}, extra={name: b"x"}, compress_extra=False))
    assert r.status == "failed" and r.reasons == ["unsafe_entry_name"]


def test_raw_backslash_traversal_name_rejected():
    """압축 파일 안의 이름을 바이트로 직접 '..\\evil.xml'로 바꾼다(zipfile은 읽을 때 '\\'를 '/'로 바꿈)."""
    data = make_hwpx({S0: section(para("x"))}, extra={"..Xevil.xml": b"x"}, compress_extra=False)
    data = data.replace(b"..Xevil.xml", b"..\\evil.xml")
    assert parse_hwpx(data).reasons == ["unsafe_entry_name"]


def test_encrypted_rejected():
    flagged = set_encrypted_flag(make_hwpx({S0: section(para("x"))}))
    assert parse_hwpx(flagged).reasons == ["encrypted"]
    manifest = make_hwpx({S0: section(para("x"))},
                         extra={"META-INF/manifest.xml": b'<manifest><file-entry><encryption-data/></file-entry></manifest>'})
    assert parse_hwpx(manifest).reasons == ["encrypted"]


def test_bad_mimetype_and_not_a_zip():
    assert parse_hwpx(make_hwpx({S0: section(para("x"))}, mimetype=b"application/zip")).reasons == ["bad_mimetype"]
    assert parse_hwpx(b"not a zip file").reasons == ["not_a_zip"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("other.txt", b"x")
    assert parse_hwpx(buf.getvalue()).reasons == ["bad_mimetype"]


def test_text_truncation_is_partial():
    r = parse_hwpx(make_hwpx({S0: section(para("가" * 500))}), ParseLimits(max_text_chars=100))
    assert r.status == "partial" and len(r.text) == 100 and "text_truncated:100" in r.reasons


def test_empty_document_is_failed():
    r = parse_hwpx(make_hwpx({S0: section("<hp:p/>")}))
    assert r.status == "failed" and r.reasons == ["no_text"]
