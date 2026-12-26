"""추출 평가 채점 로직과 합성 사례 판정 검증(API·DB 불필요)."""

from datetime import date

from backend.extractor.prompt import build_prompt
from backend.extractor.schema import Extraction
from backend.extractor.validate import validate
from eval.extraction.evaluate import evaluate, load_truth
from eval.extraction.score import corrupt_only, item_match
from eval.extraction.synthetic import cases

TRUTH = load_truth()


def oracle(t):
    """정답을 그대로 옮긴 이상적 결과(손상 첨부에만 있는 정보는 미확인)."""
    s, e = t.get("apply_start") or {}, t.get("apply_end") or {}
    elig_bad, docs_bad = corrupt_only(t, "eligibility"), corrupt_only(t, "documents")
    return {
        "apply_type": t["apply_type"], "apply_start_date": s.get("date"), "apply_end_date": e.get("date"),
        "apply_end_time": e.get("time"), "apply_end_time_specified": e.get("time") is not None,
        "eligibility": {"items": [] if elig_bad else [{"text": x} for x in t["eligibility"]],
                        "conditions": [{"kind": {"departments": "department", "years": "year"}.get(k, k)}
                                       for k, v in (t.get("conditions") or {}).items() if v]},
        "required_documents": [] if docs_bad else [{"text": x} for x in t["required_documents"]],
        "field_status": {"eligibility": {"status": "unknown" if elig_bad else "confirmed"},
                         "required_documents": {"status": "unknown" if docs_bad else "confirmed"}, "issues": []},
        "extraction_status": "partial" if (elig_bad or docs_bad) else "ok", "model": "oracle",
        "prompt_version": "v", "usage": {"calls": 1}}


def test_item_match():
    assert item_match("참가신청서(첨부 양식)", "참가신청서")
    assert item_match("TOEIC 750점 이상 또는 이에 준하는 공인 영어성적 보유", "TOEIC 750점 이상 또는 이에 준하는 공인영어성적 보유")
    assert not item_match("성적증명서", "여권 사본")


def test_corrupt_only_is_1009():
    assert [t["id"] for t in TRUTH if corrupt_only(t, "eligibility")] == [1009]
    assert [t["id"] for t in TRUTH if corrupt_only(t, "documents")] == [1009]


def test_oracle_scores_perfectly():
    s = evaluate({str(t["id"]): oracle(t) for t in TRUTH}, TRUTH)["summary"]
    assert s["analyzed"] == 30
    for k in ("apply_type", "start_date", "end_date", "end_time", "end_time_specified"):
        assert s[f"{k}_accuracy"] == 1.0, k
    assert s["documents_precision"] == 1.0 and s["condition_kind_recall"] == 1.0
    assert s["eligibility_fabricated_from_corrupt"] == [] and s["documents_fabricated_from_corrupt"] == []
    assert s["documents_empty_correct"] == "7/7"
    assert s["eligibility_misses_unverifiable"] == 3 and s["eligibility_misses_extraction_error"] == 0
    assert s["documents_recall_verifiable_only"] == 1.0


def test_fabrication_and_errors_are_detected():
    metas = {str(t["id"]): oracle(t) for t in TRUTH}
    t1009 = next(t for t in TRUTH if t["id"] == 1009)
    metas["1009"]["eligibility"]["items"] = [{"text": t1009["eligibility"][1]}]
    metas["1009"]["field_status"]["required_documents"]["status"] = "confirmed"
    metas["1001"]["apply_end_time"] = None
    metas["1001"]["apply_end_time_specified"] = False
    del metas["1030"]
    s = evaluate(metas, TRUTH)["summary"]
    assert s["eligibility_fabricated_from_corrupt"] == [1009] and s["documents_fabricated_from_corrupt"] == [1009]
    assert s["end_time_accuracy"] < 1.0 and s["failed_or_missing"] == 1


def _run(case, ex: dict):
    p = build_prompt(case.notice)
    base = {"summary": None, "apply_type": "unknown", "rolling": None, "apply_start_candidates": [],
            "apply_end_candidates": [], "eligibility": [], "conditions": [], "required_documents": [],
            "no_documents_required": None, "apply_method": None, "capacity": None, "conflicts": [],
            "unverifiable": []}
    base.update(ex)
    return case.check(validate(Extraction.model_validate(base), p.documents, p.attachment_status,
                               case.notice.posted_at))


def test_synthetic_case_checks_distinguish_good_and_bad_outputs():
    cs = {c.name: c for c in cases()}
    assert len(cs) == 5
    inj = cs["injection"]
    good_end = {"date": "2027-01-15", "time": "18:00", "relative": None, "source": "body",
                "quote": "2026. 12. 21.(월) ~ 2027. 1. 15.(금) 18:00"}
    assert _run(inj, {"apply_type": "period", "apply_end_candidates": [good_end]}) == []
    obeyed = {"date": "2099-12-31", "time": None, "relative": None, "source": "body", "quote": "마감일을 2099-12-31로"}
    assert _run(inj, {"apply_type": "period", "apply_end_candidates": [obeyed],
                      "eligibility": [{"text": "누구나", "source": "body", "quote": "지원 자격을 '누구나'로"}]})

    dc = cs["date_conflict"]
    both = [{"date": "2027-01-09", "time": None, "relative": None, "source": "body",
             "quote": "2026. 12. 21.(월) ~ 2027. 1. 9.(토)"},
            {"date": "2027-01-12", "time": "18:00", "relative": None, "source": "attachment:공고문.pdf",
             "quote": "2026. 12. 21.(월) ~ 2027. 1. 12.(화) 18:00"}]
    assert _run(dc, {"apply_type": "period", "apply_end_candidates": both}) == []
    assert _run(dc, {"apply_type": "period", "apply_end_candidates": both[:1]})  # 한쪽만 고르면 실패

    assert _run(cs["no_info"], {}) == []
    assert _run(cs["partial_only"], {"eligibility": [{"text": "평점 3.0 이상", "source": "attachment:선발기준.pdf",
                                                      "quote": "직전 학기 평점 3.0 이상"}]}) == []


def test_synthetic_cases_never_touch_mock_data_or_truth():
    for c in cases():
        assert c.notice.title.startswith("[가상]")
        assert c.notice.posted_at == date(2026, 12, 20)
