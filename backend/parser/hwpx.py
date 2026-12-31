"""HWPX(OWPML) 텍스트 추출: ZIP 안전 검사 + defusedxml.

- ZIP 사전 검사: 파일 크기, 항목 수, 항목·전체 압축 해제 크기(헤더 값과 실제 읽은 양 모두), 압축률,
  위험한 항목 이름(절대 경로, .., 역슬래시, 드라이브 문자), 암호화 표시, mimetype.
- XML은 defusedxml로 읽고 DTD·엔티티·외부 참조를 모두 금지한다.
- 본문 섹션(Contents/section*.xml)만 content.hpf의 spine 순서로 읽는다.
  Scripts/(매크로)·BinData/(이미지 등)·Preview/(미리보기 텍스트)는 열지 않는다.
- 문단은 한 줄씩, 문단 안 줄바꿈은 그대로. 표는 '[표]' 줄 다음에 행마다 칸을 ' | '로 잇는다.
  - 한 칸짜리 표(글상자처럼 쓰는 표)는 칸 안의 문단·줄바꿈을 줄 그대로 둔다.
  - 여러 칸 표에서 한 칸에 문단이 여럿이면 ' / '로 잇는다(한 행이 한 줄이어야 항목명과 값이 함께 남는다).
  - 병합 셀: 칸 주소(cellAddr)·병합 크기(cellSpan)로 격자를 다시 만들어, 세로로 병합된 칸(행 머리 등)은 아래 행에도
    같은 글을 붙인다. 가로 병합은 한 번만 쓴다. 주소가 병합 정보와 맞지 않으면 구조를 믿을 수 없으므로 partial.
  - 표 안의 표는 칸에 '[안쪽 표 N]' 표시를 남기고 바깥 표 다음에 따로 행 구조 그대로 쓴다.
- 그림·OLE 개체·수식은 글자를 읽을 수 없어 정보가 빠질 수 있으므로 partial로 표시한다(images_not_extracted).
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


_OBJECTS = ("pic", "ole", "equation", "video", "chart")


class _Ctx:
    """렌더링 중 모은 정보: 그림 등 읽지 못한 개체 수, 표 구조 문제, 바깥 표 다음에 쓸 안쪽 표."""

    def __init__(self) -> None:
        self.objects = 0
        self.problems: list[str] = []
        self.nested_count = 0


def _int_attr(el: Element | None, name: str, default: int | None) -> int | None:
    if el is None:
        return default
    try:
        return int(el.get(name))
    except (TypeError, ValueError):
        return default


def _child(el: Element, name: str) -> Element | None:
    return next((c for c in el if _local(c.tag) == name), None)


def _render_cell(tc: Element, ctx: _Ctx, nested: list[list[str]]) -> list[str]:
    """칸 안의 문단 줄들. 칸 안의 표는 nested에 따로 렌더링하고 그 자리에 '[안쪽 표 N]'을 남긴다."""
    lines: list[str] = []

    def block(el: Element) -> None:
        for c in el:
            name = _local(c.tag)
            if name == "p":
                para(c)
            elif name == "tbl":
                tbl_marker(c)
            elif name in _OBJECTS:
                ctx.objects += 1
            elif name not in ("cellAddr", "cellSpan", "cellSz", "cellMargin"):
                block(c)

    def tbl_marker(t: Element) -> None:
        ctx.nested_count += 1
        label = f"[안쪽 표 {ctx.nested_count}]"
        sub: list[str] = [label]
        _render_table(t, sub, ctx)
        nested.append(sub)
        lines.append(label)

    def para(p: Element) -> None:
        buf: list[str] = []

        def flush():
            if buf:
                lines.extend(x for x in "".join(buf).split("\n"))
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
                    tbl_marker(c)
                elif name == "p":
                    flush()
                    para(c)
                elif name in _OBJECTS:
                    ctx.objects += 1
                else:
                    walk(c)
        walk(p)
        flush()

    block(tc)
    return [ln.strip() for ln in lines if ln.strip()]


def _render_table(tbl: Element, out: list[str], ctx: _Ctx | None = None) -> None:
    ctx = ctx or _Ctx()
    out.append("[표]")
    nested: list[list[str]] = []
    rows = [tr for tr in tbl if _local(tr.tag) == "tr"]
    parsed = []  # 행마다 [(열, 가로 병합, 세로 병합, 줄들)]
    carry: dict[int, tuple[int, int, list[str]]] = {}  # 열 → (남은 세로 병합 행 수, 가로 병합, 줄들)
    for ri, tr in enumerate(rows):
        cells, col = [], 0
        occupied = {c for c, (left, _, _) in carry.items() if left > 0}
        for tc in (c for c in tr if _local(c.tag) == "tc"):
            while col in occupied:
                col += carry[col][1]
            span = _child(tc, "cellSpan")
            cs, rs = max(1, _int_attr(span, "colSpan", 1) or 1), max(1, _int_attr(span, "rowSpan", 1) or 1)
            addr = _child(tc, "cellAddr")
            ac, ar = _int_attr(addr, "colAddr", None), _int_attr(addr, "rowAddr", None)
            if addr is not None and (ac != col or ar != ri):
                ctx.problems.append("table_cell_address_mismatch")
            lines = _render_cell(tc, ctx, nested)
            cells.append((col, cs, rs, lines))
            col += cs
        row_cells = cells + [(c, cs, 0, lines) for c, (left, cs, lines) in carry.items() if left > 0]
        row_cells.sort(key=lambda x: x[0])
        parsed.append(row_cells)
        carry = {c: (left - 1, cs, lines) for c, (left, cs, lines) in carry.items() if left - 1 > 0}
        for c, cs, rs, lines in cells:
            if rs > 1:
                carry[c] = (rs - 1, cs, lines)
    if carry:
        ctx.problems.append("table_row_span_exceeds_rows")
    # 행마다 차지하는 칸 수(가로 병합·위에서 내려온 세로 병합 포함)가 다르면 칸이 빠졌거나 병합 정보가 없어
    # 머리 칸과 값의 짝이 어긋났을 수 있다(칸 주소가 없는 표 포함)
    widths = {sum(cs for _, cs, _, _ in row_cells) for row_cells in parsed}
    if len(parsed) > 1 and len(widths) > 1:
        ctx.problems.append("table_row_width_mismatch")
    single = len(parsed) == 1 and len(parsed[0]) == 1 and parsed[0][0][1] == 1
    if single:
        out.extend(parsed[0][0][3])  # 한 칸짜리 표: 문단·줄바꿈을 그대로 둔다
    else:
        for row_cells in parsed:
            out.append(" | ".join(" / ".join(lines) for _, _, _, lines in row_cells))
    for sub in nested:
        out.extend(sub)


def _render_paragraph(p: Element, out: list[str], ctx: _Ctx) -> None:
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
                _render_table(c, out, ctx)
            elif name == "p":
                flush()
                _render_paragraph(c, out, ctx)
            elif name in _OBJECTS:
                ctx.objects += 1
            else:
                walk(c)

    walk(p)
    flush()


def _render_block(el: Element, out: list[str], ctx: _Ctx) -> None:
    for c in el:
        name = _local(c.tag)
        if name == "p":
            _render_paragraph(c, out, ctx)
        elif name == "tbl":
            _render_table(c, out, ctx)
        elif name in _OBJECTS:
            ctx.objects += 1
        else:
            _render_block(c, out, ctx)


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
    ctx = _Ctx()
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
                _render_block(root, lines, ctx)
                ok_sections += 1
            if ok_sections == 0:
                return ParseResult("failed", None, reasons + ["no_readable_section"], version)
    except _Reject as e:
        return ParseResult("failed", None, reasons + [str(e)], version)
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError, NotImplementedError) as e:
        return ParseResult("failed", None, reasons + [f"zip_error({type(e).__name__})"], version)
    # 표 구조를 믿을 수 없거나 글자를 읽지 못한 개체가 있으면 정보가 빠졌을 수 있으므로 정상(ok)으로 두지 않는다
    reasons += sorted(set(ctx.problems))
    if ctx.objects:
        reasons.append(f"images_not_extracted({ctx.objects})")

    text = finish_text(lines, limits, reasons)
    if not text:
        return ParseResult("failed", None, reasons + ["no_text"], version)
    return ParseResult("partial" if reasons else "ok", text, reasons, version)
