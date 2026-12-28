"""날짜 역할 검증 평가(API 호출 없음).

    .venv\\Scripts\\python -m eval.extraction.date_roles_eval          # 사례 평가
    .venv\\Scripts\\python -m eval.extraction.date_roles_eval --db     # + 개발 DB 회귀(읽기 전용)

1) 사례 평가: 모델이 낸 날짜 후보(혼동한 후보 포함)를 검증기에 넣어 저장될 신청 마감일과 기준 시각의 모집 상태를
   기대값과 비교한다. '잘못된 모집 중'(기대는 open이 아닌데 open)은 따로 센다.
2) DB 회귀: 개발 DB에 저장된 신청 기간 근거 인용문이 새 역할 검증에서도 '신청'으로 판정되는지 확인한다.
   (모델 원본 응답은 저장하지 않으므로 저장된 근거로 확인한다. DB는 읽기만 한다.)
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HERE = Path(__file__).resolve().parent


def run_cases() -> dict[str, Any]:
    from backend.agent.clock import recruit_status
    from backend.db.repository import deadline_at
    from backend.extractor.schema import Extraction
    from backend.extractor.validate import validate

    data = json.loads((HERE / "date_roles_cases.json").read_text(encoding="utf-8"))
    now = datetime.fromisoformat(data["reference_time"])
    rows = []
    for c in data["cases"]:
        ex = Extraction.model_validate({"apply_type": "period", "apply_start_candidates": c["start"],
                                        "apply_end_candidates": c["end"]})
        status_map = {k: "ok" for k in c["docs"] if k != "body"}
        v = validate(ex, c["docs"], status_map, date.fromisoformat(c["posted"]))
        meta = SimpleNamespace(extraction_status="ok", field_status=v.field_status, apply_type=v.apply_type,
                               apply_start_date=v.apply_start_date, apply_start_time=v.apply_start_time,
                               apply_end_at=deadline_at(v.apply_end_date, v.apply_end_time))
        status, _ = recruit_status(meta, now)
        end = v.apply_end_date.isoformat() if v.apply_end_date else None
        ok = end == c["expected_end"] and status == c["expected_status"]
        rows.append({"id": c["id"], "note": c["note"], "expected_end": c["expected_end"], "end": end,
                     "expected_status": c["expected_status"], "status": status, "ok": ok,
                     "false_open": status == "open" and c["expected_status"] != "open",
                     "rejected": v.field_status["apply_period"].get("date_roles_rejected", [])})
    return {"n": len(rows), "ok": sum(r["ok"] for r in rows), "false_open": sum(r["false_open"] for r in rows),
            "rows": rows}


def run_db() -> dict[str, Any]:
    from sqlalchemy import select

    from backend.db.models import Attachment, Notice, NoticeMeta
    from backend.db.session import readonly_session
    from backend.extractor.validate import _Checker, _model_date

    out = []
    with readonly_session() as s:
        rows = s.execute(select(Notice, NoticeMeta).join(NoticeMeta, NoticeMeta.notice_id == Notice.id)
                         .order_by(Notice.source_id)).all()
        for n, m in rows:
            docs = {"body": n.body_text or ""}
            for a in s.scalars(select(Attachment).where(Attachment.notice_id == n.id)):
                if a.extracted_text:
                    docs[f"attachment:{a.filename}"] = a.extracted_text
            ck = _Checker(docs, {}, n.posted_at)
            for fld, d in (("apply_start", m.apply_start_date), ("apply_end", m.apply_end_date)):
                if d is None:
                    continue
                for e in (x for x in (m.evidence or []) if x["field"] == fld):
                    role = ck.date_role(e["source"], e["quote"], d)
                    out.append({"id": n.source_id, "field": fld, "date": d.isoformat(), "role": role})
    bad = [r for r in out if r["role"] != "apply"]
    return {"checked": len(out), "notices": len({r["id"] for r in out}), "not_apply": bad}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", action="store_true", help="개발 DB 저장 근거 회귀 확인(읽기 전용)")
    args = ap.parse_args(argv)
    res: dict[str, Any] = {"cases": run_cases()}
    if args.db:
        res["db_regression"] = run_db()
    json.dump(res, sys.stdout, ensure_ascii=False, indent=2)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
