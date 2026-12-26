"""문서 파서 실행 명령(수집기와 독립).

    .venv\\Scripts\\python -m backend.parser.run                 # pending만
    .venv\\Scripts\\python -m backend.parser.run --retry-failed  # + failed
    .venv\\Scripts\\python -m backend.parser.run --retry-partial # + partial
    .venv\\Scripts\\python -m backend.parser.run --outdated      # + 파서 버전이 바뀐 첨부
    .venv\\Scripts\\python -m backend.parser.run --all           # 다운로드된 첨부 전체
"""

from __future__ import annotations

import argparse
import json
import sys

from sqlalchemy.orm import sessionmaker

from backend import config
from backend.db.session import get_engine
from backend.parser.pipeline import parse_attachments


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="첨부파일(PDF·HWPX) 텍스트 추출")
    ap.add_argument("--retry-failed", action="store_true", help="failed 상태도 다시 파싱")
    ap.add_argument("--retry-partial", action="store_true", help="partial 상태도 다시 파싱")
    ap.add_argument("--outdated", action="store_true", help="파서 버전이 현재와 다른 첨부도 다시 파싱")
    ap.add_argument("--all", dest="all_", action="store_true", help="다운로드된 첨부 전체를 다시 파싱")
    args = ap.parse_args(argv)
    factory = sessionmaker(bind=get_engine(), expire_on_commit=False)
    report = parse_attachments(factory, config.collector_settings().storage_dir, retry_failed=args.retry_failed,
                               retry_partial=args.retry_partial, outdated=args.outdated, all_=args.all_)
    print(json.dumps(vars(report), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
