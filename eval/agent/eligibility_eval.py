"""규칙 엔진의 지원 가능 여부 판정을 평가용 정답(가상 학생 cs_ai_3rd)과 비교한다(읽기 전용, API 호출 없음).

    .venv\\Scripts\\python -m eval.agent.eligibility_eval
    .venv\\Scripts\\python -m eval.agent.eligibility_eval --details

정답 데이터는 이 평가 코드에서만 읽는다. 엔진·Agent에는 정답을 넘기지 않는다.
분류:
- match: 정답과 같음
- critical: 반대 방향 오류(가능↔불가)와, 정답이 '판단 불가'인데 엔진이 가능·불가를 단정한 과신
- conservative: 정답은 가능·불가인데 엔진이 '판단 불가'로 보류
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

TRUTH = Path(__file__).resolve().parents[1] / "truth" / "mock_notices_truth.json"

# 정답 페르소나 설명을 사용자 조건으로 옮긴 것. 학과는 '컴퓨터·AI 관련 학과'의 대표값으로 컴퓨터공학과를 쓴다.
# 본교 소속은 페르소나 설명에 명시되어 있지 않으므로 두 경우를 모두 평가한다.
PERSONA_PROFILES = {
    "cs_ai_3rd": {"department": "컴퓨터공학과", "year": 3, "enrollment": "재학", "degree": "학부"},
}


def classify(truth: str, engine: str) -> str:
    if truth == engine:
        return "match"
    if engine == "unknown":
        return "conservative"
    return "critical"


def compare(truth_verdicts: dict[str, str], engine_verdicts: dict[str, str]) -> dict[str, Any]:
    rows = []
    for sid, tv in sorted(truth_verdicts.items()):
        ev = engine_verdicts.get(sid, "missing")
        rows.append({"id": sid, "truth": tv, "engine": ev, "class": classify(tv, ev) if ev != "missing" else "missing"})
    cnt = Counter(r["class"] for r in rows)
    n = len(rows)
    decided = [r for r in rows if r["engine"] in ("eligible", "ineligible")]
    return {"n": n, "match": cnt["match"], "accuracy": round(cnt["match"] / n, 3) if n else None,
            "critical": cnt["critical"], "conservative": cnt["conservative"], "missing": cnt["missing"],
            "decided": len(decided),
            "decided_precision": round(sum(r["class"] == "match" for r in decided) / len(decided), 3) if decided else None,
            "confusion": dict(Counter(f"{r['truth']}→{r['engine']}" for r in rows)), "rows": rows}


def engine_verdicts(profile: dict[str, Any], school_member: bool | None) -> dict[str, dict[str, Any]]:
    from backend import config
    from backend.agent.clock import ReferenceClock
    from backend.agent.profile import UserProfile
    from backend.agent.tools import judge, load_views
    from backend.db.session import readonly_session

    st = config.agent_settings()
    clock = ReferenceClock.from_settings(st)
    p = UserProfile.model_validate({**profile, "school_member": school_member})
    out = {}
    with readonly_session() as s:
        for v in load_views(s, ["mock_site"]):
            r = judge(v, p, clock, st.school_names)
            out[v.notice.source_id] = {"verdict": r.verdict, "limits": r.limits, "missing": r.missing_info,
                                       "fails": [c.condition for c in r.checks if c.result == "fail"]}
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--details", action="store_true")
    args = ap.parse_args(argv)
    truth = json.loads(TRUTH.read_text(encoding="utf-8"))
    report = {}
    for pid, prof in PERSONA_PROFILES.items():
        tv = {str(t["id"]): t["persona_verdicts"][pid]["verdict"] for t in truth["notices"]}
        for sm, label in ((True, "school_member_stated"), (None, "school_member_not_stated")):
            ev = engine_verdicts(prof, sm)
            res = compare(tv, {k: v["verdict"] for k, v in ev.items()})
            if args.details:
                for r in res["rows"]:
                    r.update({k: ev.get(r["id"], {}).get(k) for k in ("limits", "missing", "fails")})
            else:
                res["rows"] = [r for r in res["rows"] if r["class"] != "match"]
            report[f"{pid}/{label}"] = res
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
