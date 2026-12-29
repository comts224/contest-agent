"""가상 공지 첨부파일(PDF·HWPX) 생성.

- PDF: fpdf2 + 맑은 고딕(Windows 기본 글꼴). 개발 PC에서 한 번 생성해 저장소에 둔다.
- HWPX: OWPML(KS X 6101) 최소 구조를 직접 작성한 zip 파일.
- source.py에서 corrupt=True인 첨부는 정상 PDF를 만든 뒤 뒷부분을 잘라 '손상 파일'로 저장한다.
  손상 여부는 파일 이름이나 서버 데이터에 드러나지 않고 eval/truth에만 기록된다.

실행: .venv\\Scripts\\python -m tools.mock_data.attachments          # 기본·updated 시나리오 첨부(전체 재생성)
      .venv\\Scripts\\python -m tools.mock_data.attachments --day2   # day2 시나리오에서 바뀐 첨부만
                                                                   # (mock_site/data/scenarios/day2_files/, 기존 파일은 건드리지 않음)
"""

from __future__ import annotations

import os
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from tools.mock_data.build import apply_modification, expand_tokens, format_period
from tools.mock_data.source import NOTICES, SCENARIO_DAY2, SCENARIO_UPDATED

ROOT = Path(__file__).resolve().parents[2]
FILES_DIR = ROOT / "mock_site" / "data" / "files"
DAY2_FILES_DIR = ROOT / "mock_site" / "data" / "scenarios" / "day2_files"
FONT_DIR = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
DISCLAIMER = "[가상 문서] 개발·테스트용으로 창작한 문서이며 실제 대학·기관과 관계가 없습니다."


# ───────────────────────── 문서 내용 ─────────────────────────
def document_blocks(n: dict, a: dict) -> tuple[str, list[tuple[str, list[str]]]]:
    """(문서 제목, [(소제목, [줄...])]) — PDF와 HWPX가 같은 내용을 쓴다."""
    stem = a["filename"].rsplit(".", 1)[0].replace("_", " ")
    title = f"{n['title']} — {stem}"
    blocks: list[tuple[str, list[str]]] = []
    contains = a.get("contains", [])
    if a.get("repeat_body"):
        blocks.append(("개요", [n["intro"]]))
        blocks.append(("신청 기간", [format_period(n["period"])]))
        if n["eligibility_in"] == "body":
            blocks.append(("지원 대상", n["eligibility"]))
        if n["documents_in"] == "body" and n["documents"]:
            blocks.append(("제출 서류", n["documents"]))
    if "eligibility" in contains:
        blocks.append(("지원 자격", n["eligibility"]))
    if "documents" in contains:
        blocks.append(("제출 서류", n["documents"]))
    if a.get("form"):
        blocks.append(("작성 양식", [f"{x} ______________________" for x in a.get("extra", [])]))
    elif a.get("extra"):
        blocks.append(("세부 내용", [expand_tokens(x) for x in a["extra"]]))
    c = n["contact"]
    blocks.append(("문의", [f"{c['dept']} (전화 {c['phone']}, 이메일 {c['email']})"]))
    return title, blocks


def plain_text(n: dict, a: dict) -> str:
    title, blocks = document_blocks(n, a)
    lines = [DISCLAIMER, "", title]
    for head, items in blocks:
        lines += ["", f"■ {head}"] + [f"- {x}" for x in items]
    return "\n".join(lines)


# ───────────────────────── PDF ─────────────────────────
def make_pdf(n: dict, a: dict) -> bytes:
    from fpdf import FPDF

    title, blocks = document_blocks(n, a)
    pdf = FPDF(format="A4")
    pdf.set_title(title)
    pdf.set_author("가상대학교(가상 데이터)")
    pdf.add_font("Malgun", "", str(FONT_DIR / "malgun.ttf"))
    pdf.add_font("Malgun", "B", str(FONT_DIR / "malgunbd.ttf"))
    pdf.set_margins(20, 20, 20)
    pdf.add_page()
    w = pdf.epw
    pdf.set_font("Malgun", "", 9)
    pdf.set_text_color(150, 100, 0)
    pdf.multi_cell(w, 5, DISCLAIMER, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    pdf.set_text_color(0, 0, 0)
    pdf.set_font("Malgun", "B", 15)
    pdf.multi_cell(w, 8, title, new_x="LMARGIN", new_y="NEXT")
    for head, items in blocks:
        pdf.ln(3)
        pdf.set_font("Malgun", "B", 11)
        pdf.multi_cell(w, 7, f"■ {head}", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Malgun", "", 10.5)
        for x in items:
            pdf.multi_cell(w, 6, f"  - {x}", new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def corrupt(data: bytes) -> bytes:
    """앞부분(헤더 포함)만 남기고 잘라낸다: 내려받다 끊긴 파일처럼 열리지 않는 PDF."""
    return data[: max(64, len(data) // 3)]


# ───────────────────────── HWPX ─────────────────────────
NS = {
    "ha": "http://www.hancom.co.kr/hwpml/2011/app",
    "hp": "http://www.hancom.co.kr/hwpml/2011/paragraph",
    "hp10": "http://www.hancom.co.kr/hwpml/2016/paragraph",
    "hs": "http://www.hancom.co.kr/hwpml/2011/section",
    "hc": "http://www.hancom.co.kr/hwpml/2011/core",
    "hh": "http://www.hancom.co.kr/hwpml/2011/head",
    "hhs": "http://www.hancom.co.kr/hwpml/2011/history",
    "hm": "http://www.hancom.co.kr/hwpml/2011/master-page",
    "hpf": "http://www.hancom.co.kr/schema/2011/hpf",
    "dc": "http://purl.org/dc/elements/1.1/",
    "opf": "http://www.idpf.org/2007/opf/",
    "ooxmlchart": "http://www.hancom.co.kr/hwpml/2016/ooxmlchart",
    "hwpunitchar": "http://www.hancom.co.kr/hwpml/2016/HwpUnitChar",
    "epub": "http://www.idpf.org/2007/ops",
    "config": "urn:oasis:names:tc:opendocument:xmlns:config:1.0",
}
XMLNS = " ".join(f'xmlns:{k}="{v}"' for k, v in NS.items())
DECL = '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>'
LANGS = ["HANGUL", "LATIN", "HANJA", "JAPANESE", "OTHER", "SYMBOL", "USER"]
FONT_REF = 'hangul="0" latin="0" hanja="0" japanese="0" other="0" symbol="0" user="0"'
ALL7 = lambda v: " ".join(f'{k}="{v}"' for k in ("hangul", "latin", "hanja", "japanese", "other", "symbol", "user"))  # noqa: E731


def _char_pr(id_: int, height: int, bold: bool) -> str:
    return (
        f'<hh:charPr id="{id_}" height="{height}" textColor="#000000" shadeColor="none" useFontSpace="0" '
        f'useKerning="0" symMark="NONE" borderFillIDRef="1">'
        f'<hh:fontRef {FONT_REF}/><hh:ratio {ALL7(100)}/><hh:spacing {ALL7(0)}/>'
        f'<hh:relSz {ALL7(100)}/><hh:offset {ALL7(0)}/>'
        + ("<hh:bold/>" if bold else "")
        + '<hh:underline type="NONE" shape="SOLID" color="#000000"/>'
        '<hh:strikeout shape="NONE" color="#000000"/><hh:outline type="NONE"/>'
        '<hh:shadow type="NONE" color="#B2B2B2" offsetX="10" offsetY="10"/></hh:charPr>'
    )


def _header_xml() -> str:
    fontfaces = "".join(
        f'<hh:fontface lang="{lang}" fontCnt="1"><hh:font id="0" face="맑은 고딕" type="TTF" isEmbedded="0">'
        f'<hh:typeInfo familyType="FCAT_GOTHIC" weight="6" proportion="4" contrast="0" strokeVariation="1" '
        f'armStyle="1" letterform="1" midline="1" xHeight="1"/></hh:font></hh:fontface>'
        for lang in LANGS
    )
    border = ('<hh:borderFill id="1" threeD="0" shadow="0" centerLine="NONE" breakCellSeparateLine="0">'
              '<hh:slash type="NONE" Crooked="0" isCounter="0"/><hh:backSlash type="NONE" Crooked="0" isCounter="0"/>'
              + "".join(f'<hh:{s} type="NONE" width="0.1 mm" color="#000000"/>'
                        for s in ("leftBorder", "rightBorder", "topBorder", "bottomBorder"))
              + '<hh:diagonal type="SOLID" width="0.1 mm" color="#000000"/></hh:borderFill>')
    para = ('<hh:paraPr id="0" tabPrIDRef="0" condense="0" fontLineHeight="0" snapToGrid="1" '
            'suppressLineNumbers="0" checked="0">'
            '<hh:align horizontal="JUSTIFY" vertical="BASELINE"/>'
            '<hh:heading type="NONE" idRef="0" level="0"/>'
            '<hh:breakSetting breakLatinWord="KEEP_WORD" breakNonLatinWord="KEEP_WORD" widowOrphan="0" '
            'keepWithNext="0" keepLines="0" pageBreakBefore="0" lineWrap="BREAK"/>'
            '<hh:autoSpacing eAsianEng="0" eAsianNum="0"/>'
            '<hh:margin><hc:intent value="0" unit="HWPUNIT"/><hc:left value="0" unit="HWPUNIT"/>'
            '<hc:right value="0" unit="HWPUNIT"/><hc:prev value="0" unit="HWPUNIT"/>'
            '<hc:next value="0" unit="HWPUNIT"/></hh:margin>'
            '<hh:lineSpacing type="PERCENT" value="160" unit="HWPUNIT"/>'
            '<hh:border borderFillIDRef="1" offsetLeft="0" offsetRight="0" offsetTop="0" offsetBottom="0" '
            'connect="0" ignoreMargin="0"/></hh:paraPr>')
    return (
        f'{DECL}<hh:head {XMLNS} version="1.4" secCnt="1">'
        '<hh:beginNum page="1" footnote="1" endnote="1" pic="1" tbl="1" equation="1"/>'
        '<hh:refList>'
        f'<hh:fontfaces itemCnt="{len(LANGS)}">{fontfaces}</hh:fontfaces>'
        f'<hh:borderFills itemCnt="1">{border}</hh:borderFills>'
        '<hh:charProperties itemCnt="3">'
        + _char_pr(0, 1000, False) + _char_pr(1, 1500, True) + _char_pr(2, 1100, True)
        + '</hh:charProperties>'
        '<hh:tabProperties itemCnt="1"><hh:tabPr id="0" autoTabLeft="0" autoTabRight="0"/></hh:tabProperties>'
        f'<hh:paraProperties itemCnt="1">{para}</hh:paraProperties>'
        '<hh:styles itemCnt="1"><hh:style id="0" type="PARA" name="바탕글" engName="Normal" paraPrIDRef="0" '
        'charPrIDRef="0" nextStyleIDRef="0" langID="1042" lockForm="0"/></hh:styles>'
        '</hh:refList>'
        '<hh:compatibleDocument targetProgram="HWP201X"><hh:layoutCompatibility/></hh:compatibleDocument>'
        '<hh:docOption><hh:linkinfo path="" pageInherit="0" footnoteInherit="0"/></hh:docOption>'
        '</hh:head>'
    )


_NOTE_PR = ('<hp:autoNumFormat type="DIGIT" userChar="" prefixChar="" suffixChar=")" supscript="0"/>'
            '<hp:noteLine length="{len}" type="SOLID" width="0.12 mm" color="#000000"/>'
            '<hp:noteSpacing betweenNotes="{between}" belowLine="567" aboveLine="850"/>'
            '<hp:numbering type="CONTINUOUS" newNum="1"/><hp:placement place="{place}" beneathText="0"/>')

SEC_PR = (
    '<hp:secPr id="" textDirection="HORIZONTAL" spaceColumns="1134" tabStop="8000" tabStopVal="4000" '
    'tabStopUnit="HWPUNIT" outlineShapeIDRef="0" memoShapeIDRef="0" textVerticalWidthHead="0" masterPageCnt="0">'
    '<hp:grid lineGrid="0" charGrid="0" wonggojiFormat="0"/>'
    '<hp:startNum pageStartsOn="BOTH" page="0" pic="0" tbl="0" equation="0"/>'
    '<hp:visibility hideFirstHeader="0" hideFirstFooter="0" hideFirstMasterPage="0" border="SHOW_ALL" '
    'fill="SHOW_ALL" hideFirstPageNum="0" hideFirstEmptyLine="0" showLineNumber="0"/>'
    '<hp:lineNumberShape restartType="0" countBy="0" distance="0" startNumber="0"/>'
    '<hp:pagePr landscape="WIDELY" width="59528" height="84186" gutterType="LEFT_ONLY">'
    '<hp:margin header="4252" footer="4252" gutter="0" left="8504" right="8504" top="5668" bottom="4252"/>'
    '</hp:pagePr>'
    '<hp:footNotePr>' + _NOTE_PR.format(len="-1", between="283", place="EACH_COLUMN") + '</hp:footNotePr>'
    '<hp:endNotePr>' + _NOTE_PR.format(len="14692344", between="0", place="END_OF_DOCUMENT") + '</hp:endNotePr>'
    + "".join(f'<hp:pageBorderFill type="{t}" borderFillIDRef="1" textBorder="PAPER" headerInside="0" '
              f'footerInside="0" fillArea="PAPER"><hp:offset left="1417" right="1417" top="1417" bottom="1417"/>'
              f'</hp:pageBorderFill>' for t in ("BOTH", "EVEN", "ODD"))
    + '</hp:secPr>'
    '<hp:ctrl><hp:colPr id="" type="NEWSPAPER" layout="LEFT" colCount="1" sameSz="1" sameGap="0"/></hp:ctrl>'
)


def _section_xml(paragraphs: list[tuple[str, int]]) -> str:
    """paragraphs: [(text, charPrIDRef)] — 첫 문단에 구역 정의(secPr)를 넣는다."""
    out = []
    for i, (text, cpr) in enumerate(paragraphs):
        head = f'<hp:run charPrIDRef="0">{SEC_PR}</hp:run>' if i == 0 else ""
        run = f'<hp:run charPrIDRef="{cpr}"><hp:t>{escape(text)}</hp:t></hp:run>' if text else \
              f'<hp:run charPrIDRef="{cpr}"/>'
        out.append(f'<hp:p id="{i}" paraPrIDRef="0" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
                   f'{head}{run}</hp:p>')
    return f'{DECL}<hs:sec {XMLNS}>' + "".join(out) + '</hs:sec>'


def make_hwpx(n: dict, a: dict) -> bytes:
    import io

    title, blocks = document_blocks(n, a)
    paras: list[tuple[str, int]] = [(DISCLAIMER, 0), ("", 0), (title, 1)]
    for head, items in blocks:
        paras += [("", 0), (f"■ {head}", 2)] + [(f"  - {x}", 0) for x in items]

    content_hpf = (
        f'{DECL}<opf:package {XMLNS} version="" unique-identifier="" id="">'
        f'<opf:metadata><opf:title>{escape(title)}</opf:title><opf:language>ko</opf:language>'
        '<opf:meta name="creator" content="text">가상대학교(가상 데이터)</opf:meta></opf:metadata>'
        '<opf:manifest>'
        '<opf:item id="header" href="Contents/header.xml" media-type="application/xml"/>'
        '<opf:item id="section0" href="Contents/section0.xml" media-type="application/xml"/>'
        '<opf:item id="settings" href="settings.xml" media-type="application/xml"/>'
        '</opf:manifest>'
        '<opf:spine><opf:itemref idref="header" linear="yes"/><opf:itemref idref="section0" linear="yes"/>'
        '</opf:spine></opf:package>'
    )
    files = {
        "version.xml": (f'{DECL}<hv:HCFVersion xmlns:hv="http://www.hancom.co.kr/hwpml/2011/version" '
                        'tagetApplication="WORDPROCESSOR" major="5" minor="1" micro="0" buildNumber="1" os="1" '
                        'xmlVersion="1.4" application="Hancom Office Hangul" appVersion="12, 0, 0, 0"/>'),
        "Contents/header.xml": _header_xml(),
        "Contents/section0.xml": _section_xml(paras),
        "Contents/content.hpf": content_hpf,
        "settings.xml": (f'{DECL}<ha:HWPApplicationSetting xmlns:ha="{NS["ha"]}" xmlns:config="{NS["config"]}">'
                         '<ha:CaretPosition listIDRef="0" paraIDRef="0" pos="0"/></ha:HWPApplicationSetting>'),
        "META-INF/container.xml": (
            f'{DECL}<ocf:container xmlns:ocf="urn:oasis:names:tc:opendocument:xmlns:container" '
            f'xmlns:hpf="{NS["hpf"]}"><ocf:rootfiles>'
            '<ocf:rootfile full-path="Contents/content.hpf" media-type="application/hwpml-package+xml"/>'
            '<ocf:rootfile full-path="Preview/PrvText.txt" media-type="text/plain"/>'
            '</ocf:rootfiles></ocf:container>'),
        "META-INF/manifest.xml": f'{DECL}<odf:manifest xmlns:odf="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"/>',
        "Preview/PrvText.txt": plain_text(n, a),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        # mimetype은 첫 항목, 무압축이어야 한다.
        z.writestr(zipfile.ZipInfo("mimetype"), "application/hwp+zip", compress_type=zipfile.ZIP_STORED)
        for name, text in files.items():
            z.writestr(name, text.encode("utf-8"), compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


# ───────────────────────── 실행 ─────────────────────────
def generate() -> list[Path]:
    written = []
    notices = NOTICES + SCENARIO_UPDATED["added"]
    for n in notices:
        for a in n["attachments"]:
            data = make_pdf(n, a) if a["type"] == "pdf" else make_hwpx(n, a)
            if a.get("corrupt"):
                data = corrupt(data)
            path = FILES_DIR / str(n["id"]) / a["filename"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            written.append(path)
    return written


def generate_day2() -> list[Path]:
    """day2 시나리오에서 내용이 바뀐 첨부만 따로 만든다(기존 files/의 바이트는 그대로 둔다)."""
    by_id = {n["id"]: n for n in NOTICES}
    written = []
    for nid, mod in SCENARIO_DAY2["modified"].items():
        names = mod.get("day2_files") or []
        if not names:
            continue
        n = apply_modification(by_id[nid], mod)
        for a in n["attachments"]:
            if a["filename"] not in names:
                continue
            data = make_pdf(n, a) if a["type"] == "pdf" else make_hwpx(n, a)
            path = DAY2_FILES_DIR / str(nid) / a["filename"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            written.append(path)
    return written


if __name__ == "__main__":
    import sys

    if "--day2" in sys.argv[1:]:
        for p in generate_day2():
            print(f"{p.relative_to(ROOT)}  ({p.stat().st_size:,} bytes)")
        raise SystemExit(0)
    for p in generate():
        print(f"{p.relative_to(ROOT)}  ({p.stat().st_size:,} bytes)")
