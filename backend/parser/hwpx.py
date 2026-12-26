"""HWPX(OWPML) 텍스트 추출: ZIP 안전 검사 + defusedxml.

- ZIP 사전 검사: 파일 크기, 항목 수, 항목·전체 압축 해제 크기(헤더 값과 실제 읽은 양 모두), 압축률,
  위험한 항목 이름(절대 경로, .., 역슬래시, 드라이브 문자), 암호화 표시, mimetype.
- XML은 defusedxml로 읽고 DTD·엔티티·외부 참조를 모두 금지한다.
- 본문 섹션(Contents/section*.xml)만 content.hpf의 spine 순서로 읽는다.
  Scripts/(매크로)·BinData/(이미지 등)·Preview/(미리보기 텍스트)는 열지 않는다.
- 문단은 한 줄씩, 문단 안 줄바꿈은 그대로. 표는 '[표]' 줄 다음에 행마다 칸을 ' | '로 잇는다.
- 일부 섹션만 읽지 못하면 나머지를 저장하고 partial, 하나도 못 읽으면 failed.
"""

from __future__ import annotations

import io
import re
import zipfile
from xml.etree.ElementTree import Element, ParseError

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import fromstring

from backend.parser.base import ParseLimits, ParseResult, finish_text, parser_version

MIMETYPE = b"application/hwp+zip"
SECTION_RE = re.compile(r"^Contents/section(\d+)\.xml$")


class _Reject(Exception):
    """문서 전체를 거부하는 사유."""


def _local(tag) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _unsafe_name(name: str) -> bool:
    return (name.startswith(("/", "\\")) or "\\" in name or re.match(r"^[A-Za-z]:", name) is not None
            or any(part == ".." for part in name.split("/")) or "\x00" in name)


def _xml(data: bytes) -> Element:
    return fromstring(data, forbid_dtd=True, forbid_entities=True, forbid_external=True)


class _Reader:
    def __init__(self, zf: zipfile.ZipFile, limits: ParseLimits):
        self.zf, self.limits, self.total = zf, limits, 0

    def read(self, name: str) -> bytes:
        with self.zf.open(name) as f:
            data = f.read(self.limits.max_entry_bytes + 1)
        if len(data) > self.limits.max_entry_bytes:
            raise _Reject(f"entry_too_large:{name}")
        self.total += len(data)
        if self.total > self.limits.max_total_uncompressed:
            raise _Reject("total_uncompressed_too_large")
        return data


def _precheck(zf: zipfile.ZipFile, limits: ParseLimits) -> None:
    infos = zf.infolist()
    if len(infos) > limits.max_zip_entries:
        raise _Reject(f"too_many_entries:{len(infos)}")
    total = 0
    for i in infos:
        if _unsafe_name(i.filename):
            raise _Reject("unsafe_entry_name")
        if i.flag_bits & 0x1:
            raise _Reject("encrypted")
        if i.file_size > limits.max_entry_bytes:
            raise _Reject(f"entry_too_large:{i.filename}")
        total += i.file_size
        if i.file_size and (i.compress_size == 0 or i.file_size / i.compress_size > limits.max_compression_ratio):
            raise _Reject(f"zip_bomb_suspected:{i.filename}")
    if total > limits.max_total_uncompressed:
        raise _Reject("total_uncompressed_too_large")


def _section_order(zf: zipfile.ZipFile, reader: _Reader, reasons: list[str]) -> list[str]:
    present = {i.filename for i in zf.infolist() if SECTION_RE.match(i.filename)}
    order: list[str] = []
    if "Contents/content.hpf" in zf.namelist():
        try:
            root = _xml(reader.read("Contents/content.hpf"))
            items = {el.get("id"): el.get("href", "") for el in root.iter() if _local(el.tag) == "item"}
            for el in root.iter():
                if _local(el.tag) == "itemref":
                    href = items.get(el.get("idref"), "")
                    if SECTION_RE.match(href) and href not in order:
                        order.append(href)
        except (ParseError, DefusedXmlException) as e:
            reasons.append(f"content_hpf_unreadable({type(e).__name__})")
    if not order:
        order = sorted(present, key=lambda n: int(SECTION_RE.match(n).group(1)))
    return order


def _t_text(t: Element) -> str:
    parts = [t.text or ""]
    for c in t:
        name = _local(c.tag)
        parts.append("\t" if name == "tab" else "\n" if name == "lineBreak" else (c.text or ""))
        parts.append(c.tail or "")
    return "".join(parts)


def _render_table(tbl: Element, out: list[str]) -> None:
    out.append("[표]")
    for tr in (c for c in tbl if _local(c.tag) == "tr"):
        cells = []
        for tc in (c for c in tr if _local(c.tag) == "tc"):
            sub: list[str] = []
            _render_block(tc, sub)
            cells.append(" ".join(ln.strip() for chunk in sub for ln in chunk.splitlines() if ln.strip()))
        out.append(" | ".join(cells))


def _render_paragraph(p: Element, out: list[str]) -> None:
    buf: list[str] = []

    def flush():
        if buf:
            out.append("".join(buf))
            buf.clear()

    def walk(el: Element):
        for c in el:
            name = _local(c.tag)
            if name == "t":
                buf.append(_t_text(c))
            elif name == "lineBreak":
                buf.append("\n")
            elif name == "tbl":
                flush()
                _render_table(c, out)
            elif name == "p":
                flush()
                _render_paragraph(c, out)
            else:
                walk(c)

    walk(p)
    flush()


def _render_block(el: Element, out: list[str]) -> None:
    for c in el:
        name = _local(c.tag)
        if name == "p":
            _render_paragraph(c, out)
        elif name == "tbl":
            _render_table(c, out)
        else:
            _render_block(c, out)


def parse_hwpx(data: bytes, limits: ParseLimits = ParseLimits()) -> ParseResult:
    version = parser_version("hwpx")
    if len(data) > limits.max_file_bytes:
        return ParseResult("failed", None, [f"file_too_large:{len(data)}"], version)
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, ValueError):
        return ParseResult("failed", None, ["not_a_zip"], version)
    reasons: list[str] = []
    lines: list[str] = []
    try:
        with zf:
            _precheck(zf, limits)
            reader = _Reader(zf, limits)
            names = zf.namelist()
            if "mimetype" not in names or reader.read("mimetype").strip() != MIMETYPE:
                raise _Reject("bad_mimetype")
            if "META-INF/manifest.xml" in names and b"encrypt" in reader.read("META-INF/manifest.xml").lower():
                raise _Reject("encrypted")
            order = _section_order(zf, reader, reasons)
            if not order:
                raise _Reject("no_sections")
            ok_sections = 0
            for name in order:
                if name not in names:
                    reasons.append(f"section_missing:{name}")
                    continue
                try:
                    root = _xml(reader.read(name))
                except (ParseError, DefusedXmlException) as e:
                    reasons.append(f"section_unreadable:{name}({type(e).__name__})")
                    continue
                _render_block(root, lines)
                ok_sections += 1
            if ok_sections == 0:
                return ParseResult("failed", None, reasons + ["no_readable_section"], version)
    except _Reject as e:
        return ParseResult("failed", None, reasons + [str(e)], version)
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError, NotImplementedError) as e:
        return ParseResult("failed", None, reasons + [f"zip_error({type(e).__name__})"], version)

    text = finish_text(lines, limits, reasons)
    if not text:
        return ParseResult("failed", None, reasons + ["no_text"], version)
    return ParseResult("partial" if reasons else "ok", text, reasons, version)
