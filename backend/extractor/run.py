"""구조화 추출 실행 명령(수집기·파서와 독립).

    .venv\\Scripts\\python -m backend.extractor.run --dry-run         # API 호출 없이 대상 수·예상 토큰·비용
    .venv\\Scripts\\python -m backend.extractor.run --live            # 실제 호출(분석 없음·오래된 분석만)
    .venv\\Scripts\\python -m backend.extractor.run --live --retry-failed
    .venv\\Scripts\\python -m backend.extractor.run --live --outdated # 모델·프롬프트 버전이 바뀐 공지도
    .venv\\Scripts\\python -m backend.extractor.run --live --force    # 전체 재분석
    .venv\\Scripts\\python -m backend.extractor.run --live --force --source-id 1013 --source-id 1018  # 특정 공지만

실제 API 호출은 --live를 줄 때만 한다. 실행 1회 요청 상한은 GEMINI_MAX_CALLS_PER_RUN(또는 --max-calls),
단계 전체 상한은 GEMINI_CALL_BUDGET이다. API 키는 출력하지 않는다.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from backend import config
from backend.db.session import get_engine
from backend.extractor.llm import client_from_settings
from backend.extractor.pipeline import report_dict, run_extraction


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="공지 구조화 정보 추출(Gemini)")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="API를 호출하지 않고 대상과 예상 비용만 계산")
    mode.add_argument("--live", action="store_true", help="실제 Gemini API 호출")
    ap.add_argument("--retry-failed", action="store_true")
    ap.add_argument("--outdated", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--limit", type=int, default=None, help="처리할 공지 수 상한")
    ap.add_argument("--max-calls", type=int, default=None, help="이번 실행의 API 요청 상한(재시도 포함)")
    ap.add_argument("--source-id", action="append", dest="source_ids", default=None,
                    help="이 공지만 대상으로 함(여러 번 지정 가능). 최신 결과도 다시 분석하려면 --force와 함께")
    ap.add_argument("--dump-responses", type=Path, default=None,
                    help="모델 원본 응답을 이 파일(JSONL)에 덧붙여 저장(디버그용, Git 제외 위치에 둘 것)")
    args = ap.parse_args(argv)

    settings = config.gemini_settings()
    if args.max_calls is not None:
        settings = replace(settings, max_calls_per_run=min(args.max_calls, settings.max_calls_per_run))
    client = None
    if args.live:
        if not settings.api_key:
            print("GEMINI_API_KEY가 설정되지 않았습니다(.env 확인).", file=sys.stderr)
            return 2
        client = client_from_settings(settings)
    factory = sessionmaker(bind=get_engine(), expire_on_commit=False)
    report = run_extraction(factory, client, model=settings.model, enabled_sources=config.enabled_sources(),
                            dry_run=args.dry_run, retry_failed=args.retry_failed, outdated=args.outdated,
                            force=args.force, limit=args.limit, source_ids=args.source_ids,
                            dump_path=args.dump_responses)
    out = {"settings": repr(settings), **report_dict(report)}
    if client is not None:
        out["budget"] = {"used_this_run": client.budget.used_run, "used_total": client.budget.used_total,
                         "total_limit": client.budget.total}
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    return 0 if report.stopped is None else 1


if __name__ == "__main__":
    sys.exit(main())
