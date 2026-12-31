"""지원 자격 표현 평가: 규칙 엔진 판정을 평가 사례의 기대값과 비교한다(DB·API 호출 없음).

    .venv\\Scripts\\python -m eval.agent.expression_eval                 # 개발용
    .venv\\Scripts\\python -m eval.agent.expression_eval --set holdout   # 별도 검증용
    .venv\\Scripts\\python -m eval.agent.expression_eval --details

기대값은 이 평가 폴더에만 있다. 엔진·Agent는 사례 파일을 읽지 않는다.
분류:
- match_decided: 기대 가능·불가와 같음
- correct_hold: 기대 '판단 불가'이고 엔진도 판단 불가(정상적인 판단 보류)
- unnecessary_hold: 기대 가능·불가인데 엔진이 판단 불가(불필요한 판단 보류)
- false_eligible: 엔진이 '지원 가능'인데 기대는 불가 또는 판단 불가(잘못된 지원 가능)
- false_ineligible: 엔진이 '지원 불가'인데 기대는 가능 또는 판단 불가(잘못된 지원 불가)
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SCHOOL_NAMES = ("가상대학교", "본교")


def classify(expected: str, engine: str) -> str:
    if engine == "eligible" and expected != "eligible":
        return "false_eligible"
    if engine == "ineligible" and expected != "ineligible":
        return "false_ineligible"
    if engine == "unknown":
        return "correct_hold" if expected == "unknown" else "unnecessary_hold"
    return "match_decided"


def run(set_name: str) -> dict[str, Any]:
    from backend.agent.eligibility import ENGINE_VERSION, evaluate
    from backend.agent.profile import UserProfile

    data = json.loads((HERE / f"cases_expressions_{set_name}.json").read_text(encoding="utf-8"))
    ref = date.fromisoformat(data["reference_date"])
    rows = []
    for c in data["cases"]:
        prof = UserProfile.model_validate({**data["base_profile"], **c["profile"]})
        r = evaluate([{"text": t, "source": "body"} for t in c["items"]], prof, ref=ref, school_names=SCHOOL_NAMES)
        rows.append({"id": c["id"], "pattern": c["pattern"], "items": c["items"], "expected": c["expected"],
                     "engine": r.verdict, "class": classify(c["expected"], r.verdict),
                     "checks": [f"{k.condition}={k.result}" for k in r.checks]})
    cnt = Counter(r["class"] for r in rows)
    n = len(rows)
    return {"set": set_name, "engine_version": ENGINE_VERSION, "n": n,
            "correct": cnt["match_decided"] + cnt["correct_hold"],
            "match_decided": cnt["match_decided"], "correct_hold": cnt["correct_hold"],
            "unnecessary_hold": cnt["unnecessary_hold"], "false_eligible": cnt["false_eligible"],
            "false_ineligible": cnt["false_ineligible"],
            "by_pattern": {p: dict(Counter(r["class"] for r in rows if r["pattern"] == p))
                           for p in dict.fromkeys(r["pattern"] for r in rows)},
            "rows": rows}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--set", choices=("dev", "holdout"), default="dev")
    ap.add_argument("--details", action="store_true")
    args = ap.parse_args(argv)
    res = run(args.set)
    if not args.details:
        res["rows"] = [r for r in res["rows"] if r["class"] not in ("match_decided", "correct_hold")]
    json.dump(res, sys.stdout, ensure_ascii=False, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
