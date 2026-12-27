"""Agent 평가 코드 테스트(DB·API 불필요)."""

import json

from eval.agent.eligibility_eval import classify, compare
from eval.agent.run_queries import load_queries, score

TRUTH_IDS = {str(t["id"]) for t in json.load(open("eval/truth/mock_notices_truth.json", encoding="utf-8"))["notices"]}


def test_classify_separates_critical_and_conservative():
    assert classify("eligible", "eligible") == "match"
    assert classify("eligible", "unknown") == "conservative"
    assert classify("eligible", "ineligible") == "critical"
    assert classify("unknown", "eligible") == "critical"  # 과신도 치명적 오류로 센다
    r = compare({"1": "eligible", "2": "ineligible", "3": "unknown"}, {"1": "unknown", "2": "ineligible", "3": "eligible"})
    assert (r["match"], r["conservative"], r["critical"]) == (1, 1, 1)
    assert r["decided_precision"] == 0.5


def test_queries_are_eight_and_reference_real_mock_ids():
    qs = load_queries()
    assert len(qs) == 8 and len({q["id"] for q in qs}) == 8
    for q in qs:
        e = q["expect"]
        for k in ("include_any", "include_all", "exclude"):
            assert set(e.get(k, [])) <= TRUTH_IDS, (q["id"], k)


def card(sid, status="open", verdict="unknown", docs="confirmed"):
    return {"notice_id": f"mock_site:{sid}", "url": "u", "mock_label": "가상",
            "period": {"status": status, "apply_end": "2027-01-09"},
            "eligibility": {"verdict": verdict, "limits": []}, "required_documents": {"status": docs},
            "unknowns": [{"field": "제출 서류", "reason": "첨부 분석 실패: 지원기준.pdf"}]}


def result(cards, message="ok", tools=("search_notices",), args=None):
    return {"status": "ok", "message": message, "cards": cards, "profile_fields": [],
            "reference": {"reference_time": "2026-12-28 12:00"}, "usage": {}, "grounding": {"removed_sentences": []},
            "trace": [{"type": "tool", "name": t, "args": args or {}} for t in tools]}


def test_score_checks():
    s = score([result([card("1001")])], {"tools_include": ["search_notices"], "include_any": ["1001"],
                                          "exclude": ["1003"], "card_statuses": ["open"]})
    assert s["passed"]
    s = score([result([card("1003", status="closed")])], {"exclude": ["1003"], "card_statuses": ["open"]})
    assert not s["passed"] and not s["checks"]["exclude"]
    s = score([result([card("1009", docs="partial")], tools=("get_notice_detail",))],
              {"card_documents_status": {"1009": "partial"}, "card_verdicts": {"1009": "unknown"},
               "card_unknowns_mention": {"1009": "지원기준.pdf"}})
    assert s["passed"]
    s = score([result([], message="모든 공지에 지원 가능합니다")], {"no_eligibility_claims": True})
    assert not s["checks"]["no_eligibility_claims"]
    s = score([result([], args={"status": ["open", "closed"]})], {"search_status_includes": ["closed"]})
    assert s["checks"]["search_status_includes"]
