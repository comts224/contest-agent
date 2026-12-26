"""PDF 텍스트 추출(pypdf, BSD).

손상 판정은 라이브러리의 복구 결과를 믿지 않고 직접 한다. 아래 중 하나라도 해당하면 '손상 징후'다.
- 파일 끝에 %%EOF가 없거나 마지막 부분에 startxref가 없음
- strict 모드로 열거나 페이지를 읽을 때 오류
- 비strict 모드로 열 때 pypdf가 경고(복구·재구성)를 남김
- 페이지 텍스트 추출 중 오류
손상 징후가 있고 텍스트가 일부 나오면 partial, 전혀 나오지 않으면 failed.
손상 징후 없이 텍스트가 없으면 failed: no_text_layer(OCR 미지원).
PDF 안의 JavaScript·첨부 객체·폼 동작은 읽지도 실행하지도 않는다(텍스트 추출만).
"""

from __future__ import annotations

import io
import logging
import warnings

from backend.parser.base import ParseLimits, ParseResult, finish_text, parser_version


class _Collect(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record):
        self.messages.append(record.getMessage()[:120])


def _short(e: Exception) -> str:
    return f"{type(e).__name__}: {str(e)[:120]}"


def parse_pdf(data: bytes, limits: ParseLimits = ParseLimits()) -> ParseResult:
    import pypdf

    version = parser_version("pdf")
    if len(data) > limits.max_file_bytes:
        return ParseResult("failed", None, [f"file_too_large:{len(data)}"], version)
    if b"%PDF-" not in data[:1024]:
        return ParseResult("failed", None, ["not_a_pdf"], version)

    handler = _Collect()
    logger = logging.getLogger("pypdf")
    logger.addHandler(handler)
    try:
        return _parse(pypdf, data, limits, version, handler)
    finally:
        logger.removeHandler(handler)


def _parse(pypdf, data: bytes, limits: ParseLimits, version: str, handler: _Collect) -> ParseResult:
    damage: list[str] = []
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        result = _read(pypdf, data, limits, version, damage)
    for msg in handler.messages + [str(w.message)[:120] for w in caught]:
        note = f"damaged:reader_warning({msg})"
        if note not in damage:
            damage.append(note)
    if isinstance(result, ParseResult):  # 열기 단계 실패
        result.reasons = damage + result.reasons
        return result
    lines, empty_pages, page_count = result
    reasons = list(damage)
    text = finish_text(lines, limits, reasons)
    if not text:
        return ParseResult("failed", None, reasons + (["damaged_no_text"] if damage else ["no_text_layer"]), version)
    if empty_pages and not damage:
        reasons.append(f"pages_without_text:{empty_pages}/{page_count}")
    return ParseResult("partial" if reasons else "ok", text, reasons, version)


def _read(pypdf, data: bytes, limits: ParseLimits, version: str, damage: list[str]):
    """성공 시 (줄 목록, 빈 페이지 수, 페이지 수), 실패 시 ParseResult(failed). damage에 손상 징후를 쌓는다."""
    if not data.rstrip().endswith(b"%%EOF"):
        damage.append("damaged:eof_marker_missing")
    if b"startxref" not in data[-2048:]:
        damage.append("damaged:startxref_missing")
    try:  # strict 모드로 열고 모든 페이지를 읽어 본다(객체는 지연 로딩되므로 열기만으로는 부족)
        strict_reader = pypdf.PdfReader(io.BytesIO(data), strict=True)
        if not strict_reader.is_encrypted:
            for page in strict_reader.pages[: limits.max_pdf_pages]:
                page.extract_text()
    except Exception as e:  # noqa: BLE001 - 어떤 오류든 손상 징후로 기록
        damage.append(f"damaged:strict_read_failed({_short(e)})")

    try:
        reader = pypdf.PdfReader(io.BytesIO(data), strict=False)
    except Exception as e:  # noqa: BLE001
        return ParseResult("failed", None, [f"open_failed({_short(e)})"], version)
    if reader.is_encrypted:
        try:
            ok = reader.decrypt("")
        except Exception:  # noqa: BLE001
            ok = 0
        if not ok:
            return ParseResult("failed", None, ["encrypted"], version)
    try:
        pages = list(reader.pages)
    except Exception as e:  # noqa: BLE001
        return ParseResult("failed", None, [f"page_tree_error({_short(e)})"], version)
    if len(pages) > limits.max_pdf_pages:
        return ParseResult("failed", None, [f"too_many_pages:{len(pages)}"], version)
    lines: list[str] = []
    empty_pages = 0
    for i, page in enumerate(pages, 1):
        try:
            text = page.extract_text() or ""
        except Exception as e:  # noqa: BLE001
            damage.append(f"damaged:page{i}_extract_failed({_short(e)})")
            continue
        if not text.strip():
            empty_pages += 1
        lines.extend(text.splitlines())
    return lines, empty_pages, len(pages)
