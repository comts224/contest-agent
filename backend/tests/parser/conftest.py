"""문서 파서 테스트 도구.

- 실제 가상 첨부(mock_site/data/files)를 그대로 쓴다(가상 공지·첨부는 변경하지 않음).
- 원문 비교용 기대값은 첨부 생성 원본(tools.mock_data)에서 가져온다: 테스트 코드에서만 허용.
- 표·손상·보안 사례는 테스트 안에서 PDF·HWPX를 직접 만든다.
"""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

from fpdf import FPDF

ROOT = Path(__file__).resolve().parents[3]
FILES = ROOT / "mock_site" / "data" / "files"
NS = ('xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph" '
      'xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section"')


def real_files(ext: str) -> list[Path]:
    return sorted(FILES.rglob(f"*.{ext}"))


def expected_text(notice_id: str, filename: str) -> str:
    """첨부 생성 원본의 전체 텍스트(테스트 전용)."""
    from tools.mock_data import source
    from tools.mock_data.attachments import plain_text

    n = next(x for x in source.NOTICES if str(x["id"]) == str(notice_id))
    a = next(x for x in n["attachments"] if x["filename"] == filename)
    return plain_text(n, a)


def source_notice(notice_id: str) -> dict:
    from tools.mock_data import source

    return next(x for x in source.NOTICES if str(x["id"]) == str(notice_id))


def norm_lines(text: str) -> list[str]:
    return [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines() if ln.strip()]


# ---- PDF ------------------------------------------------------------------------------------------
def make_pdf(pages: list[str], *, encrypt: bool = False) -> bytes:
    pdf = FPDF()
    pdf.set_compression(False)
    if encrypt:
        pdf.set_encryption(owner_password="owner", user_password="user")
    for text in pages:
        pdf.add_page()
        if text:
            pdf.set_font("Helvetica", size=12)
            for line in text.splitlines():
                pdf.cell(0, 8, line, new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


# ---- HWPX -----------------------------------------------------------------------------------------
def para(*runs: str) -> str:
    inner = "".join(f"<hp:run><hp:t>{r}</hp:t></hp:run>" for r in runs)
    return f"<hp:p>{inner}</hp:p>"


def table(rows: list[list[str]]) -> str:
    trs = "".join("<hp:tr>" + "".join(f"<hp:tc><hp:subList>{c}</hp:subList></hp:tc>" for c in row) + "</hp:tr>"
                  for row in rows)
    return f"<hp:p><hp:run><hp:tbl>{trs}</hp:tbl></hp:run></hp:p>"


def section(body: str, prolog: str = "") -> bytes:
    return (f'<?xml version="1.0" encoding="UTF-8"?>{prolog}<hs:sec {NS}>{body}</hs:sec>').encode("utf-8")


def content_hpf(section_names: list[str]) -> bytes:
    items = "".join(f'<opf:item id="s{i}" href="{n}" media-type="application/xml"/>'
                    for i, n in enumerate(section_names))
    spine = "".join(f'<opf:itemref idref="s{i}"/>' for i in range(len(section_names)))
    return (f'<?xml version="1.0" encoding="UTF-8"?><opf:package xmlns:opf="http://www.idpf.org/2007/opf/">'
            f"<opf:manifest>{items}</opf:manifest><opf:spine>{spine}</opf:spine></opf:package>").encode("utf-8")


def make_hwpx(sections: dict[str, bytes], *, spine: list[str] | None = None, extra: dict[str, bytes] | None = None,
              mimetype: bytes = b"application/hwp+zip", compress_extra: bool = True) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(zipfile.ZipInfo("mimetype"), mimetype)  # 무압축
        hpf_names = spine if spine is not None else list(sections)
        z.writestr("Contents/content.hpf", content_hpf(hpf_names), zipfile.ZIP_DEFLATED)
        for name, data in sections.items():
            z.writestr(name, data, zipfile.ZIP_DEFLATED)
        for name, data in (extra or {}).items():
            z.writestr(name, data, zipfile.ZIP_DEFLATED if compress_extra else zipfile.ZIP_STORED)
    return buf.getvalue()


def set_encrypted_flag(data: bytes) -> bytes:
    """ZIP의 모든 항목에 암호화 플래그(bit 0)를 세운다(로컬 헤더와 중앙 디렉터리 모두)."""
    b = bytearray(data)
    for sig, off in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        i = b.find(sig)
        while i != -1:
            b[i + off] |= 0x01
            i = b.find(sig, i + 4)
    return bytes(b)
