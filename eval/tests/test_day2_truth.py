"""day2 시연 시나리오: 공개 데이터와 정답 분리, 기존 정답 불변."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "mock_site" / "data"
PUBLIC_KEYS = {"id", "category", "title", "department", "posted_at", "views", "body_html", "attachments"}


def _load(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def test_day2_public_has_no_truth_fields():
    sc = _load(DATA / "scenarios" / "day2.json")
    assert set(sc) == {"modified", "added", "hidden", "attachment_overrides"}
    for n in sc["modified"] + sc["added"]:
        assert set(n) == PUBLIC_KEYS, n["id"]
        assert not any(k in json.dumps(n, ensure_ascii=False) for k in ("persona_verdicts", "conditions", "corrupt"))
    assert sc["attachment_overrides"] == {"1001": ["공고문.pdf"]}
    assert (DATA / "scenarios" / "day2_files" / "1001" / "공고문.pdf").is_file()


def test_day2_truth_matches_public_and_base_truth_untouched():
    sc = _load(DATA / "scenarios" / "day2.json")
    t = _load(ROOT / "eval" / "truth" / "scenario_day2_truth.json")
    assert [n["id"] for n in t["modified"]] == [n["id"] for n in sc["modified"]] == [1001, 1006, 1004]
    assert [n["id"] for n in t["added"]] == [n["id"] for n in sc["added"]] == t["expected_new"] == [1033, 1034]
    verdict = {n["id"]: n["persona_verdicts"]["cs_ai_3rd"]["verdict"] for n in t["modified"] + t["added"]}
    assert verdict == {1001: "eligible", 1006: "eligible", 1004: "eligible", 1033: "eligible", 1034: "ineligible"}
    assert next(n for n in t["modified"] if n["id"] == 1001)["apply_end"]["datetime"] == "2027-01-16T17:00:00+09:00"
    base = _load(ROOT / "eval" / "truth" / "mock_notices_truth.json")
    assert "day2" not in base["scenarios"] and len(base["notices"]) == 30
