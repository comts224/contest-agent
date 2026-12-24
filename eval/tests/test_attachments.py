"""첨부파일 검증: 정상 파일과 의도적 손상 파일을 정답(truth) 기준으로 구분해 확인한다."""

import json
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from eval.reference import load_truth

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "mock_site" / "data"
FILES = DATA / "files"
DISCLAIMER = "[가상 문서]"
HP_T = "{http://www.hancom.co.kr/hwpml/2011/paragraph}t"

TRUTH = load_truth()
CORRUPTED = {(c["notice_id"], c["filename"]) for c in TRUTH["corrupted_attachments"]}


def _public_attachments():
    base = json.loads((DATA / "notices.json").read_text(encoding="utf-8"))
    sc = json.loads((DATA / "scenarios" / "updated.json").read_text(encoding="utf-8"))
    seen = {}
    for n in base + sc["modified"] + sc["added"]:
        for a in n["attachments"]:
            seen[(n["id"], a["filename"])] = a["type"]
    return sorted((nid, fn, t) for (nid, fn), t in seen.items())


ATTACHMENTS = _public_attachments()
NORMAL = [x for x in ATTACHMENTS if (x[0], x[1]) not in CORRUPTED]
BROKEN = [x for x in ATTACHMENTS if (x[0], x[1]) in CORRUPTED]
TRUTH_BY_ID = {t["id"]: t for t in TRUTH["notices"]}


def _hwpx_text(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        parts = sorted(n for n in z.namelist() if re.fullmatch(r"Contents/section\d+\.xml", n))
        return "\n".join("".join(e.text or "" for e in ET.fromstring(z.read(p)).iter(HP_T)) for p in parts)


def test_every_listed_attachment_exists():
    missing = [f"{nid}/{fn}" for nid, fn, _ in ATTACHMENTS if not (FILES / str(nid) / fn).is_file()]
    assert not missing, missing


def test_no_unlisted_files_on_disk():
    listed = {(str(nid), fn) for nid, fn, _ in ATTACHMENTS}
    on_disk = {(p.parent.name, p.name) for p in FILES.rglob("*") if p.is_file()}
    assert on_disk == listed


def test_corrupted_cases_exist_and_are_few():
    assert len(BROKEN) >= 1
    assert len(NORMAL) >= 10


# ───────── 정상 파일 ─────────
@pytest.mark.parametrize("nid,fn,ftype", [x for x in NORMAL if x[2] == "pdf"])
def test_normal_pdf_is_complete(nid, fn, ftype):
    data = (FILES / str(nid) / fn).read_bytes()
    assert data.startswith(b"%PDF-")
    assert b"startxref" in data[-1024:] and data.rstrip().endswith(b"%%EOF")
    assert re.search(rb"/Type\s*/Page\b", data)


@pytest.mark.parametrize("nid,fn,ftype", [x for x in NORMAL if x[2] == "hwpx"])
def test_normal_hwpx_structure_and_text(nid, fn, ftype):
    path = FILES / str(nid) / fn
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None
        first = z.infolist()[0]
        assert first.filename == "mimetype" and first.compress_type == zipfile.ZIP_STORED
        assert z.read("mimetype") == b"application/hwp+zip"
        for name in z.namelist():
            if name.endswith((".xml", ".hpf")):
                ET.fromstring(z.read(name))  # 올바른 XML인지
    text = _hwpx_text(path)
    assert DISCLAIMER in text
    assert TRUTH_BY_ID.get(nid, {}).get("title", "[가상]") in text


@pytest.mark.parametrize("nid,fn,ftype", [x for x in NORMAL if x[2] == "hwpx"])
def test_hwpx_contains_info_it_should_hold(nid, fn, ftype):
    t = TRUTH_BY_ID.get(nid)
    if t is None:
        pytest.skip("시나리오 공지")
    att = next(a for a in t["attachments"] if a["filename"] == fn)
    text = _hwpx_text(FILES / str(nid) / fn)
    if "eligibility" in att["contains"]:
        for e in t["eligibility"]:
            assert e in text, (nid, e)
    if "documents" in att["contains"]:
        for d in t["required_documents"]:
            assert d in text, (nid, d)


# ───────── 손상 파일 ─────────
@pytest.mark.parametrize("nid,fn,ftype", BROKEN)
def test_corrupted_file_is_detectably_broken(nid, fn, ftype):
    data = (FILES / str(nid) / fn).read_bytes()
    assert len(data) > 0
    if ftype == "pdf":
        assert data.startswith(b"%PDF-")          # 겉보기엔 PDF
        assert b"%%EOF" not in data                # 끝부분이 잘려 있음
        assert b"startxref" not in data
    else:
        with pytest.raises(zipfile.BadZipFile):
            zipfile.ZipFile(FILES / str(nid) / fn).testzip()


@pytest.mark.parametrize("nid,fn,ftype", BROKEN)
def test_corrupted_file_is_not_flagged_publicly(nid, fn, ftype):
    """서버 공개 데이터와 파일 이름만으로는 손상 여부를 알 수 없어야 한다."""
    assert "손상" not in fn and "corrupt" not in fn.lower()
    raw = (DATA / "notices.json").read_text(encoding="utf-8")
    assert "corrupt" not in raw and "손상" not in raw
