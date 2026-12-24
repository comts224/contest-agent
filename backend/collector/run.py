"""수집 실행 명령.

    .venv\\Scripts\\python -m backend.collector.run --source mock_site

종료 코드: 0 성공, 2 일부 실패(partial), 1 실패.
"""

from __future__ import annotations

import argparse
import json
import sys

from sqlalchemy.orm import sessionmaker

from backend import config
from backend.collector.pipeline import run_collection
from backend.collector.sources import build_source
from backend.collector.storage import AttachmentStore
from backend.db.session import get_engine


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="공지 수집기(현재 가상 공지 샌드박스만 지원)")
    ap.add_argument("--source", required=True, help="출처 코드(ENABLED_SOURCES에 있어야 함)")
    args = ap.parse_args(argv)

    settings = config.collector_settings()
    source = build_source(args.source, settings)
    factory = sessionmaker(bind=get_engine(), expire_on_commit=False)
    try:
        report = run_collection(factory, source, AttachmentStore(settings.storage_dir),
                                enabled_sources=config.enabled_sources())
    finally:
        source.fetcher.close()
    summary = {k: v for k, v in vars(report).items() if k != "errors"}
    summary["errors"] = report.errors[:20]
    summary["errors_total"] = len(report.errors)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return {"succeeded": 0, "partial": 2}.get(report.status, 1)


if __name__ == "__main__":
    sys.exit(main())
