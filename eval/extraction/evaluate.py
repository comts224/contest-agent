"""개발 DB의 notice_meta를 정답과 비교한다(읽기 전용, API 호출 없음).

    .venv\\Scripts\\python -m eval.extraction.evaluate            # 요약
    .venv\\Scripts\\python -m eval.extraction.evaluate --details  # 공지별 결과 포함
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from eval.extraction.score import aggregate, score_notice

TRUTH = Path(__file__).resolve().parents[1] / "truth" / "mock_notices_truth.json"
META_FIELDS = ("apply_type", "apply_start_date", "apply_start_time", "apply_end_date", "apply_end_time",
               "apply_end_time_specified", "eligibility", "required_documents", "field_status",
               "extraction_status", "model", "prompt_version", "usage")


def load_truth() -> list[dict[str, Any]]:
    return json.loads(TRUTH.read_text(encoding="utf-8"))["notices"]


def metas_by_source_id(s: Session, source: str = "mock_site") -> dict[str, dict[str, Any]]:
    from backend.db.models import Notice, NoticeMeta

    rows = s.execute(select(Notice.source_id, NoticeMeta).join(NoticeMeta, NoticeMeta.notice_id == Notice.id)
                     .where(Notice.source == source)).all()
    return {sid: {f: getattr(m, f) for f in META_FIELDS} for sid, m in rows}


def evaluate(metas: dict[str, dict[str, Any]], truth: list[dict[str, Any]]) -> dict[str, Any]:
    rows = [score_notice(t, metas.get(str(t["id"]))) for t in truth]
    summary = aggregate(rows)
    models = {(m.get("model"), m.get("prompt_version")) for m in metas.values()}
    summary["models"] = sorted(f"{a}/{b}" for a, b in models)
    summary["usage_total"] = {k: sum((m.get("usage") or {}).get(k, 0) for m in metas.values())
                              for k in ("input_tokens", "output_tokens", "thinking_tokens", "calls")}
    return {"summary": summary, "rows": rows}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="추출 정확도 평가(정답 비교)")
    ap.add_argument("--details", action="store_true")
    args = ap.parse_args(argv)
    from backend.db.session import get_engine

    with Session(get_engine()) as s:
        result = evaluate(metas_by_source_id(s), load_truth())
    out = result if args.details else result["summary"]
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
