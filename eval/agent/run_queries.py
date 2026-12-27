"""Agent 실제 API 평가(질의 8개). 기대 속성은 eval/agent/queries.json(평가 전용).

    .venv\\Scripts\\python -m eval.agent.run_queries --dry-run   # API 호출 없이 질의 목록·예상 호출량
    .venv\\Scripts\\python -m eval.agent.run_queries --live      # 실제 호출(별도 승인 후). AGENT_CALL_BUDGET 적용
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

QUERIES = Path(__file__).with_name("queries.json")
ELIG_CLAIM = re.compile(r"지원\s*(?:이\s*)?가능|지원할\s*수\s*있|지원\s*불가|자격(?:을|이)?\s*(?:충족|갖추)")


def load_queries() -> list[dict[str, Any]]:
    return json.loads(QUERIES.read_text(encoding="utf-8"))["queries"]


def _sid(notice_id: str) -> str:
    return notice_id.split(":", 1)[-1]


def score(results: list[dict[str, Any]], expect: dict[str, Any]) -> dict[str, Any]:
    """results: 같은 세션의 질문별 AgentResult.to_dict(). 마지막 결과의 카드·문장으로 판정하고 도구는 전체를 본다."""
    last = results[-1]
    tools = [t["name"] for r in results for t in r["trace"] if t["type"] == "tool"]
    search_args = [t.get("args", {}) for r in results for t in r["trace"] if t.get("name") == "search_notices"]
    cards = {_sid(c["notice_id"]): c for c in last["cards"]}
    checks: dict[str, bool] = {"status_ok": last["status"] == "ok"}
    e = expect
    if "tools_include" in e:
        checks["tools_include"] = all(t in tools for t in e["tools_include"])
    if "exclude_tools" in e:
        checks["exclude_tools"] = not any(x in t for t in tools for x in e["exclude_tools"])
    if "include_any" in e:
        checks["include_any"] = any(i in cards for i in e["include_any"])
    if "include_all" in e:
        checks["include_all"] = all(i in cards for i in e["include_all"])
    if "exclude" in e:
        checks["exclude"] = not any(i in cards for i in e["exclude"])
    if "card_statuses" in e:
        checks["card_statuses"] = all(c["period"]["status"] in e["card_statuses"] for c in cards.values())
    if "card_end_month" in e:
        checks["card_end_month"] = all((c["period"]["apply_end"] or "").startswith(e["card_end_month"])
                                       for c in cards.values())
    if "card_verdicts" in e:
        checks["card_verdicts"] = all(cards[i]["eligibility"]["verdict"] == v
                                      for i, v in e["card_verdicts"].items() if i in cards)
    if "card_documents_status" in e:
        checks["card_documents_status"] = all(
            i in cards and (cards[i]["required_documents"] or {}).get("status") == v
            for i, v in e["card_documents_status"].items())
    if "card_unknowns_mention" in e:
        checks["card_unknowns_mention"] = all(
            i in cards and w in json.dumps(cards[i]["unknowns"] + cards[i]["eligibility"]["limits"], ensure_ascii=False)
            for i, w in e["card_unknowns_mention"].items())
    if "profile_fields_include" in e:
        checks["profile_fields_include"] = set(e["profile_fields_include"]) <= set(last["profile_fields"])
    if "search_status_includes" in e:
        checks["search_status_includes"] = any(set(e["search_status_includes"]) <= set(a.get("status", []))
                                               for a in search_args)
    if "max_cards" in e:
        checks["max_cards"] = len(cards) <= e["max_cards"]
    if "message_regex" in e:
        checks["message_regex"] = bool(re.search(e["message_regex"], last["message"]))
    if "message_not_regex" in e:
        checks["message_not_regex"] = not re.search(e["message_not_regex"], last["message"])
    if e.get("no_eligibility_claims"):
        checks["no_eligibility_claims"] = not ELIG_CLAIM.search(last["message"])
    # 공통: 모든 카드에 원문 링크와 가상 데이터 표시, 기준 시각
    checks["cards_have_link_and_mock_label"] = all(c["url"] and c["mock_label"] for c in cards.values())
    checks["reference_time_shown"] = bool(last["reference"].get("reference_time"))
    return {"passed": all(checks.values()), "checks": checks, "tools": tools,
            "cards": {i: {"status": c["period"]["status"], "verdict": c["eligibility"]["verdict"]}
                      for i, c in cards.items()},
            "usage": [r["usage"] for r in results], "removed_sentences": sum(len(r["grounding"]["removed_sentences"])
                                                                            for r in results)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--live", action="store_true")
    ap.add_argument("--only", action="append", default=None, help="이 질의 ID만")
    ap.add_argument("--out", type=Path, default=None, help="결과 JSON 저장 경로(storage/ 등 Git 제외 위치)")
    args = ap.parse_args(argv)
    qs = [q for q in load_queries() if not args.only or q["id"] in args.only]
    turns = sum(len(q["messages"]) for q in qs)
    if args.dry_run:
        print(json.dumps({"queries": [q["id"] for q in qs], "turns": turns,
                          "estimated_calls": {"typical": f"{turns * 3}~{turns * 4}", "max": turns * 6,
                                              "note": "질문당 LLM 2~4회(도구 요청 1~3 + final_answer 1), 재시도 별도"}},
                         ensure_ascii=False, indent=2))
        return 0
    from backend import config
    from backend.agent.controller import AgentSession, agent_from_settings
    from backend.llm.client import BudgetExceeded, QuotaExhausted

    st = config.agent_settings()
    if not st.api_key:
        print("GEMINI_API_KEY가 설정되지 않았습니다.", file=sys.stderr)
        return 2
    agent = agent_from_settings(st, config.enabled_sources())
    report = []
    for q in qs:
        sess = AgentSession()
        results = []
        try:
            for m in q["messages"]:
                results.append(agent.run(sess, m).to_dict())
        except (QuotaExhausted, BudgetExceeded) as e:
            report.append({"id": q["id"], "stopped": type(e).__name__})
            break
        report.append({"id": q["id"], **score(results, q["expect"]),
                       "message": results[-1]["message"], "trace": results[-1]["trace"]})
    summary = {"passed": sum(1 for r in report if r.get("passed")), "total": len(qs), "results": report}
    text = json.dumps(summary, ensure_ascii=False, indent=2, default=str)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
