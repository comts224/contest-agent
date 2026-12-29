"""통합 갱신 명령.

    .venv\\Scripts\\python -m backend.refresh.run --source mock_site               # 수집·파싱·감지(추출은 대상만 계산)
    .venv\\Scripts\\python -m backend.refresh.run --source mock_site --live        # + 신규·변경 공지만 Gemini 추출
    .venv\\Scripts\\python -m backend.refresh.run --baseline                       # 기준점만 만들기(수집·추출 없음)

- --live일 때만 Gemini를 호출한다. 실행 1회 상한은 --max-calls(기본 REFRESH_MAX_GEMINI_CALLS, 5)와
  GEMINI_MAX_CALLS_PER_RUN 중 작은 값, 전체 상한은 GEMINI_CALL_BUDGET(재시도 포함).
- 이미 실행 중이면 종료 코드 3으로 바로 끝난다(중복 실행 방지).
- 종료 코드: 0 ok, 2 partial, 1 failed, 3 이미 실행 중, 4 설정 오류.
- 실제 학교·외부 사이트 수집기는 없다(ENABLED_SOURCES·등록된 수집기만).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import replace

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from backend import config
from backend.db.models import NoticeSnapshot
from backend.db.session import get_engine
from backend.refresh.pipeline import RefreshLocked, RefreshSteps, StepResult, advisory_lock, run_refresh


def _collect_step(source_code: str):
    def step() -> StepResult:
        from backend.collector.pipeline import run_collection
        from backend.collector.sources import build_source
        from backend.collector.storage import AttachmentStore

        settings = config.collector_settings()
        source = build_source(source_code, settings)
        factory = sessionmaker(bind=get_engine(), expire_on_commit=False)
        try:
            rep = run_collection(factory, source, AttachmentStore(settings.storage_dir),
                                 enabled_sources=config.enabled_sources())
        finally:
            source.fetcher.close()
        summary = {k: v for k, v in vars(rep).items() if k not in ("errors", "status")}
        summary["errors_total"] = len(rep.errors)
        summary["errors"] = [{k: e.get(k) for k in ("stage", "kind", "message") if k in e} for e in rep.errors[:5]]
        status = {"succeeded": "ok", "partial": "partial"}.get(rep.status, "failed")
        return StepResult(status, summary)
    return step


def _parse_step() -> StepResult:
    from backend.parser.pipeline import parse_attachments

    factory = sessionmaker(bind=get_engine(), expire_on_commit=False)
    rep = parse_attachments(factory, config.collector_settings().storage_dir)
    summary = {k: v for k, v in vars(rep).items() if k != "results"}
    return StepResult("partial" if rep.failed or rep.partial else "ok", summary)


def _extract_step(max_calls: int):
    def step(live: bool) -> StepResult:
        from backend.extractor.llm import client_from_settings
        from backend.extractor.pipeline import run_extraction

        settings = config.gemini_settings()
        settings = replace(settings, max_calls_per_run=min(max_calls, settings.max_calls_per_run))
        factory = sessionmaker(bind=get_engine(), expire_on_commit=False)
        client = None
        if live:
            if not settings.api_key:
                return StepResult("failed", {"error": "GEMINI_API_KEY가 설정되지 않음"})
            client = client_from_settings(settings)
        rep = run_extraction(factory, client, model=settings.model, enabled_sources=config.enabled_sources(),
                             dry_run=not live)
        summary = {"dry_run": not live, "selected": rep.selected, "ok": rep.ok, "partial": rep.partial,
                   "failed": rep.failed, "stopped": rep.stopped, "max_calls": settings.max_calls_per_run,
                   "targets": [r.get("source_id") for r in rep.results][:20],
                   "kept_previous": [x.get("source_id") for x in rep.skipped
                                     if str(x.get("reason", "")).startswith("kept_previous")]}
        calls = client.budget.used_run if client is not None else 0
        status = "partial" if (rep.stopped or rep.failed or summary["kept_previous"]) else "ok"
        return StepResult(status, summary, gemini_calls=calls)
    return step


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="통합 갱신(수집→파싱→추출→중요 변경 감지)")
    ap.add_argument("--source", default=None, help="출처 코드(ENABLED_SOURCES에 있어야 함)")
    ap.add_argument("--live", action="store_true", help="신규·변경 공지를 실제 Gemini로 추출")
    ap.add_argument("--max-calls", type=int, default=int(os.environ.get("REFRESH_MAX_GEMINI_CALLS", "5")),
                    help="이번 실행의 Gemini 요청 상한(재시도 포함)")
    ap.add_argument("--baseline", action="store_true", help="수집·추출 없이 기준점(스냅샷)만 만든다")
    ap.add_argument("--trigger", choices=("manual", "scheduled"), default="manual")
    args = ap.parse_args(argv)

    engine = get_engine()
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    if args.baseline:
        if args.live or args.source:
            print("--baseline은 --source·--live와 함께 쓰지 않습니다.", file=sys.stderr)
            return 4
        with factory() as s:
            if s.execute(select(func.count()).select_from(NoticeSnapshot)).scalar_one():
                print("이미 기준점이 있습니다. 기준점은 처음 한 번만 만듭니다.", file=sys.stderr)
                return 4
        steps = RefreshSteps(None, None, None)
        trigger = "baseline"
    else:
        if not args.source:
            print("--source가 필요합니다(예: --source mock_site).", file=sys.stderr)
            return 4
        if args.max_calls < 1:
            print("--max-calls는 1 이상이어야 합니다.", file=sys.stderr)
            return 4
        steps = RefreshSteps(_collect_step(args.source), _parse_step, _extract_step(args.max_calls))
        trigger = args.trigger
    try:
        run = run_refresh(factory, steps, enabled_sources=config.enabled_sources(), trigger=trigger,
                          live=args.live, lock=lambda: advisory_lock(engine))
    except RefreshLocked as e:
        print(str(e), file=sys.stderr)
        return 3
    print(json.dumps({"refresh_run_id": run.id, "status": run.status, "trigger": run.trigger, "live": run.live,
                      "gemini_calls": run.gemini_calls, "error": run.error, "steps": run.steps},
                     ensure_ascii=False, indent=2, default=str))
    return {"ok": 0, "partial": 2}.get(run.status, 1)


if __name__ == "__main__":
    sys.exit(main())
