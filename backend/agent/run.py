"""AI Agent 실행 명령(핵심 로직 확인용 CLI. FastAPI·React 연결은 다음 단계).

    .venv\\Scripts\\python -m backend.agent.run --dry-run                       # API 호출 없이 설정·호출 상한·예상량
    .venv\\Scripts\\python -m backend.agent.run --live -m "12월에 신청할 수 있는 AI 공모전 찾아줘"
    .venv\\Scripts\\python -m backend.agent.run --live -m "컴퓨터공학과 3학년 학부 재학생이야" -m "지원할 만한 장학금 있어?"
    .venv\\Scripts\\python -m backend.agent.run --live --profile-json "{\\"year\\": 3}" -m "..."   # 화면 입력값 대신

-m을 여러 번 주면 같은 세션에서 차례로 묻는다. 실제 호출은 --live일 때만 하며, 요청 상한은
AGENT_MAX_CALLS_PER_RUN(또는 --max-calls)·AGENT_CALL_BUDGET이다(storage/agent_calls.jsonl). API 키는 출력하지 않는다.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace

from backend import config
from backend.agent.controller import ALL_DECLARATIONS, AgentSession, agent_from_settings
from backend.llm.client import BudgetExceeded, CallBudget, QuotaExhausted


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="교내 공지 AI Agent")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="API를 호출하지 않고 설정과 호출 상한만 확인")
    mode.add_argument("--live", action="store_true", help="실제 Gemini API 호출")
    ap.add_argument("-m", "--message", action="append", default=[], help="질문(여러 번 지정하면 같은 세션에서 차례로)")
    ap.add_argument("--profile-json", default=None, help="화면 입력값에 해당하는 사용자 조건(JSON)")
    ap.add_argument("--max-calls", type=int, default=None, help="이번 실행의 API 요청 상한(재시도 포함)")
    ap.add_argument("--json", action="store_true", help="결과 전체를 JSON으로 출력")
    args = ap.parse_args(argv)

    settings = config.agent_settings()
    if args.max_calls is not None:
        settings = replace(settings, max_calls_per_run=min(args.max_calls, settings.max_calls_per_run))
    budget = CallBudget(settings.max_calls_per_run, settings.call_budget, settings.usage_log)
    info = {"settings": repr(settings), "budget_used_total": budget.used_total,
            "budget_total": settings.call_budget, "per_turn": {"llm_calls": settings.max_llm_calls_per_turn,
                                                               "tool_calls": settings.max_tool_calls_per_turn},
            "tools": [d["name"] for d in ALL_DECLARATIONS],
            "tool_declaration_chars": len(json.dumps(ALL_DECLARATIONS, ensure_ascii=False))}
    if args.dry_run:
        info["estimated_calls"] = {"per_question_typical": "2~4 (도구 요청 1~3 + final_answer 1)",
                                   "per_question_max": settings.max_llm_calls_per_turn,
                                   "questions": len(args.message)}
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    if not settings.api_key:
        print("GEMINI_API_KEY가 설정되지 않았습니다(.env 확인).", file=sys.stderr)
        return 2
    if not args.message:
        print("-m 으로 질문을 주세요.", file=sys.stderr)
        return 2
    agent = agent_from_settings(settings, config.enabled_sources())
    sess = AgentSession()
    form = json.loads(args.profile_json) if args.profile_json else None
    outs = []
    for i, msg in enumerate(args.message):
        try:
            r = agent.run(sess, msg, profile_form=form if i == 0 else None)
        except (QuotaExhausted, BudgetExceeded) as e:
            print(f"중단: {type(e).__name__}", file=sys.stderr)
            return 3
        outs.append(r.to_dict())
        if not args.json:
            print(f"\n[질문] {msg}\n[{r.reference['label']}] 상태={r.status} LLM={r.usage['llm_calls']} 도구={r.usage['tool_calls']}")
            print(r.message)
            for c in r.cards:
                p, e = c["period"], c["eligibility"]
                print(f" - {c['title']} ({c['notice_id']}) [{p['status_label']}] {p['apply_start']}~{p['apply_end']}"
                      f"{' ' + p['end_time'] if p['end_time'] else ''} | {e['verdict_label']}"
                      f"(개인 자격: {e['personal_verdict_label']}, {e['team_status_label']}) | {c['url']}")
            for q in r.follow_up_questions:
                print(f" ? {q}")
            print(" trace:", " → ".join(t.get("name") or t["type"] for t in r.trace))
    if args.json:
        print(json.dumps(outs, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
