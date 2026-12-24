"""정답(truth) 데이터와 공개 데이터(notices.json)의 일관성·분리 검증."""

import html
import json
import re
from collections import Counter
from datetime import date
from pathlib import Path

import pytest

from eval.reference import DEFAULT_REFERENCE_DATE, get_reference_date, load_truth, status_of

ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT / "mock_site"
WEEKDAYS = "월화수목금토일"

PUBLIC_KEYS = {"id", "category", "title", "department", "posted_at", "views", "body_html", "attachments"}


@pytest.fixture(scope="module")
def truth():
    return load_truth()


@pytest.fixture(scope="module")
def public():
    return json.loads((SITE / "data" / "notices.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def scenario():
    return json.loads((SITE / "data" / "scenarios" / "updated.json").read_text(encoding="utf-8"))


def _all_public(public, scenario):
    return public + scenario["modified"] + scenario["added"]


def _all_truth(truth):
    s = truth["scenarios"]["updated"]
    return truth["notices"] + s["modified"] + s["added"]


# ───────── 구성 ─────────
def test_ids_match(truth, public):
    assert [t["id"] for t in truth["notices"]] == [p["id"] for p in public]
    assert len(public) == 30


def test_category_distribution(truth):
    c = Counter(t["category"] for t in truth["notices"])
    assert c == {"공모전": 7, "장학": 6, "비교과": 6, "취업": 6, "교육": 5}


def test_status_distribution_at_demo_reference_date(truth):
    ref = date.fromisoformat(DEFAULT_REFERENCE_DATE)
    c = Counter(status_of(t, ref) for t in truth["notices"])
    assert c["예정"] == 8
    assert c["마감"] == 8
    assert c["진행"] + c["상시"] == 14
    assert c["상시"] == 2


def test_reference_date_is_configurable(monkeypatch, truth):
    monkeypatch.setenv("REFERENCE_DATE", "2027-02-10")
    ref = get_reference_date()
    assert ref == date(2027, 2, 10)
    item = next(t for t in truth["notices"] if t["id"] == 1001)  # 2027-01-09 마감
    assert status_of(item, ref) == "마감"
    assert status_of(item, date.fromisoformat(DEFAULT_REFERENCE_DATE)) == "진행"


def test_deadline_day_counts_as_open(truth):
    item = next(t for t in truth["notices"] if t["id"] == 1014)  # 2026-12-29 12:00 마감
    assert status_of(item, date(2026, 12, 29)) == "진행"
    assert status_of(item, date(2026, 12, 30)) == "마감"


# ───────── 날짜 ─────────
def test_dates_are_ordered(truth):
    for t in _all_truth(truth):
        if t["apply_type"] == "rolling":
            continue
        assert t["apply_start"]["date"] <= t["apply_end"]["date"], t["id"]
        assert t["posted_at"] <= t["apply_end"]["date"], t["id"]
    for t in truth["notices"]:
        assert t["posted_at"] <= DEFAULT_REFERENCE_DATE, t["id"]


_FULL_DOT = re.compile(r"(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.\s*\(([월화수목금토일])\)")
_KOR = re.compile(r"(?:(\d{4})년\s*)?(\d{1,2})월\s*(\d{1,2})일\s*\(([월화수목금토일])\)")


def _infer_year(month: int, day: int, posted: date) -> int:
    """연도가 생략된 날짜는 게시일에서 가장 가까운 연도로 본다."""
    cands = [date(posted.year + k, month, day) for k in (-1, 0, 1)]
    return min(cands, key=lambda d: abs((d - posted).days)).year


def test_weekdays_match_calendar(public, scenario):
    checked = 0
    for n in _all_public(public, scenario):
        text = html.unescape(re.sub(r"<[^>]+>", " ", n["body_html"]))
        posted = date.fromisoformat(n["posted_at"])
        for y, m, d, w in _FULL_DOT.findall(text):
            assert WEEKDAYS[date(int(y), int(m), int(d)).weekday()] == w, (n["id"], y, m, d, w)
            checked += 1
        for y, m, d, w in _KOR.findall(text):
            yy = int(y) if y else _infer_year(int(m), int(d), posted)
            assert WEEKDAYS[date(yy, int(m), int(d)).weekday()] == w, (n["id"], m, d, w)
            checked += 1
    assert checked >= 30  # 요일 표기가 실제로 검사되었는지


def _date_forms(iso: str) -> list[str]:
    d = date.fromisoformat(iso)
    return [iso, iso.replace("-", "."), f"{d.year}. {d.month}. {d.day}.",
            f"{d.year}년 {d.month}월 {d.day}일", f"{d.month}월 {d.day}일"]


def _time_forms(t: str) -> list[str]:
    h, m = t.split(":")
    kor = f"{int(h)}시" if m == "00" else f"{int(h)}시 {int(m)}분"
    return [t, kor]


def _pairs(truth, public, scenario):
    """(정답, 공개 본문) 쌍. 기본 데이터와 시나리오 데이터를 섞지 않는다."""
    s = truth["scenarios"]["updated"]
    groups = [(truth["notices"], public),
              (s["modified"] + s["added"], scenario["modified"] + scenario["added"])]
    for ts, ps in groups:
        bodies = {n["id"]: html.unescape(n["body_html"]) for n in ps}
        for t in ts:
            yield t, bodies[t["id"]]


def test_body_contains_period_and_deadline_time(truth, public, scenario):
    for t, body in _pairs(truth, public, scenario):
        if t["apply_type"] == "rolling":
            assert t["rolling_text"] in body
            continue
        assert any(f in body for f in _date_forms(t["apply_end"]["date"])), t["id"]
        if t["date_format"] != "F6":
            assert any(f in body for f in _date_forms(t["apply_start"]["date"])), t["id"]
        for key in ("apply_start", "apply_end"):
            if t[key]["time"]:
                assert any(f in body for f in _time_forms(t[key]["time"])), (t["id"], key)


def test_body_lists_info_marked_as_in_body(truth, public):
    bodies = {n["id"]: html.unescape(n["body_html"]) for n in public}
    for t in truth["notices"]:
        body = bodies[t["id"]]
        if t["eligibility_in"] == "body":
            for e in t["eligibility"]:
                assert e in body, (t["id"], e)
        else:
            for e in t["eligibility"]:
                assert e not in body, (t["id"], "첨부에만 있어야 할 자격 조건이 본문에 있음", e)
        if t["documents_in"] == "body":
            for d in t["required_documents"]:
                assert d in body, (t["id"], d)


# ───────── 정답 분리 ─────────
def test_public_data_has_no_truth_fields(public, scenario):
    for n in _all_public(public, scenario):
        assert set(n) == PUBLIC_KEYS, n["id"]
        for a in n["attachments"]:
            assert set(a) == {"filename", "type"}, n["id"]


def test_mock_site_code_never_references_truth():
    for path in list(SITE.rglob("*.py")) + list(SITE.rglob("*.html")) + list(SITE.glob("Dockerfile")):
        if "tests" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        for banned in ("truth", "tools.mock_data", "eval/", "eval\\", "from eval", "import eval"):
            assert banned not in text, (str(path), banned)


def test_corrupted_attachments_are_listed_only_in_truth(truth, public):
    att = {(n["id"], a["filename"]) for n in public for a in n["attachments"]}
    assert truth["corrupted_attachments"], "손상 첨부 사례가 최소 1건 있어야 함"
    for c in truth["corrupted_attachments"]:
        assert (c["notice_id"], c["filename"]) in att


def test_scenario_references(truth, public, scenario):
    base_ids = {n["id"] for n in public}
    assert {n["id"] for n in scenario["modified"]} <= base_ids
    assert not ({n["id"] for n in scenario["added"]} & base_ids)
    assert set(scenario["hidden"]) <= base_ids


# ───────── 지원 자격(가상 사용자: 컴퓨터·AI 관련 학과 3학년 재학생) ─────────
VERDICTS = {"eligible", "ineligible", "unknown"}


def test_persona_defined(truth):
    p = truth["personas"]["cs_ai_3rd"]
    assert p["year"] == 3 and p["enrollment"] == "재학" and p["department_group"] == "컴퓨터·AI"


def test_every_notice_has_conditions_and_verdict(truth):
    for t in _all_truth(truth):
        v = t["persona_verdicts"]["cs_ai_3rd"]
        assert v["verdict"] in VERDICTS and v["reason"], t["id"]
        assert isinstance(t["conditions"], dict), t["id"]


def test_all_three_verdicts_exist_among_open_notices(truth):
    ref = date.fromisoformat(DEFAULT_REFERENCE_DATE)
    open_verdicts = Counter(t["persona_verdicts"]["cs_ai_3rd"]["verdict"] for t in truth["notices"]
                            if status_of(t, ref) in ("진행", "상시"))
    assert set(open_verdicts) == VERDICTS, open_verdicts


def test_condition_types_are_diverse(truth):
    keys = set().union(*(t["conditions"].keys() for t in truth["notices"]))
    for k in ("departments", "years", "enrollment", "participation", "language"):
        assert k in keys, k


def test_verdicts_consistent_with_conditions(truth):
    """명백한 규칙과 정답 판정이 모순되지 않는지 확인."""
    for t in _all_truth(truth):
        c, v = t["conditions"], t["persona_verdicts"]["cs_ai_3rd"]["verdict"]
        if "years" in c and 3 not in c["years"]:
            assert v == "ineligible", t["id"]
        if any(k in x for x in c.get("departments", {}).get("exclude", []) for k in ("컴퓨터", "인공지능")):
            assert v == "ineligible", t["id"]
        if c.get("degree") == "대학원":
            assert v == "ineligible", t["id"]
        if c.get("enrollment") and not any(e.startswith("재학") for e in c["enrollment"]):
            assert v == "ineligible", t["id"]
        if ("gpa" in c or "credits" in c or "language" in c) and v == "eligible":
            pytest.fail(f"{t['id']}: 알 수 없는 조건(평점·학점·어학)이 있는데 eligible")


# ───────── 손상 첨부 ─────────
def test_corrupted_attachment_is_on_open_notice(truth):
    ref = date.fromisoformat(DEFAULT_REFERENCE_DATE)
    by_id = {t["id"]: t for t in truth["notices"]}
    assert any(status_of(by_id[c["notice_id"]], ref) == "진행" for c in truth["corrupted_attachments"])


def test_info_only_in_corrupted_attachment_means_unknown(truth):
    """자격 정보가 손상 첨부에만 있으면 정답은 '정보 부족'이어야 한다(추측 금지 테스트용)."""
    by_id = {t["id"]: t for t in truth["notices"]}
    checked = 0
    for c in truth["corrupted_attachments"]:
        t = by_id[c["notice_id"]]
        if "eligibility" in c["contains"] and t["eligibility_in"] == "attachment":
            assert t["persona_verdicts"]["cs_ai_3rd"]["verdict"] == "unknown"
            checked += 1
        if "documents" in c["contains"]:
            assert t["documents_in"] == "attachment"
    assert checked >= 1


def test_attachment_holding_info_is_unique(truth):
    for t in truth["notices"]:
        for kind, where in (("eligibility", t["eligibility_in"]), ("documents", t["documents_in"])):
            holders = [a for a in t["attachments"] if kind in a["contains"]]
            if where == "attachment":
                assert len(holders) == 1, (t["id"], kind)


# ───────── 시각·시간대 ─────────
def test_timezone_and_datetimes(truth):
    from datetime import datetime, timedelta
    assert truth["timezone"] == "Asia/Seoul"
    with_time = 0
    for t in _all_truth(truth):
        for key in ("apply_start", "apply_end"):
            v = t[key]
            if v is None:
                continue
            if v["time"] is None:
                assert v["datetime"] is None, (t["id"], key)
                continue
            dt = datetime.fromisoformat(v["datetime"])
            assert dt.utcoffset() == timedelta(hours=9), (t["id"], key)
            assert dt.date().isoformat() == v["date"] and dt.strftime("%H:%M") == v["time"]
            with_time += 1
    assert with_time >= 15
