"""시연 DB(contest_agent_demo) 준비·사용 도구. 개발 DB·테스트 DB와 분리한다.

    .venv\\Scripts\\python -m tools.demo_db plan                    # 무엇을 할지 보여 주기만 함(기본)
    .venv\\Scripts\\python -m tools.demo_db create --yes            # 개발 DB를 복사해 시연 DB 생성 + 첨부 저장소 복사
    .venv\\Scripts\\python -m tools.demo_db run <모듈> [인자...]      # 시연 DB·시연 저장소로 명령 실행
        예) run backend.refresh.run --baseline
            run backend.refresh.run --source mock_site --live
            run uvicorn backend.api.app:app --host 127.0.0.1 --port 8200

- 시연 DB 이름은 `_demo`로 끝나야 하고 개발 DB·테스트 DB 이름과 달라야 한다. 이미 있으면 만들지 않는다(덮어쓰기·삭제 기능 없음).
- 생성은 `CREATE DATABASE ... TEMPLATE <개발 DB>`라서 개발 DB에 다른 연결(API 서버 등)이 없어야 한다. 개발 DB는 읽기만 한다.
- 시연 첨부 저장소는 storage_demo/(Git 제외). 개발 저장소의 첨부는 복사만 하고 지우지 않는다.
- Gemini 호출 기록은 개발과 같은 storage/에 남겨(LLM_USAGE_DIR) 전체 호출 상한을 하나로 계산한다.
- 접속 주소·비밀번호는 출력하지 않는다.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from backend import config

DEMO_DB = os.environ.get("DEMO_DB_NAME", "contest_agent_demo")
DEMO_STORAGE = config.ROOT / "storage_demo"
NAME_RE = re.compile(r"^[a-z0-9_]+_demo$")


def _urls():
    dev = make_url(config.database_url())
    test = make_url(config.test_database_url()) if config.test_database_url() else None
    if not NAME_RE.fullmatch(DEMO_DB):
        raise SystemExit(f"시연 DB 이름은 _demo로 끝나야 합니다: {DEMO_DB!r}")
    if DEMO_DB in {dev.database, test.database if test else None}:
        raise SystemExit("시연 DB 이름이 개발·테스트 DB와 같습니다. 중단합니다.")
    if dev.database.endswith("_demo"):
        raise SystemExit("DATABASE_URL이 이미 시연 DB를 가리킵니다. 개발 DB 설정에서 실행하세요.")
    return dev, dev.set(database=DEMO_DB)


def _exists(dev) -> bool:
    eng = create_engine(dev.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with eng.connect() as c:
            return c.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": DEMO_DB}).first() is not None
    finally:
        eng.dispose()


def plan() -> int:
    dev, _ = _urls()
    src_dir = config.collector_settings().storage_dir / "attachments"
    print(f"개발 DB: {dev.database} (읽기만 함)")
    print(f"시연 DB: {DEMO_DB} ({'이미 있음' if _exists(dev) else '없음 → create로 생성'})")
    print(f"첨부 복사: {src_dir} → {DEMO_STORAGE / 'attachments'} ({sum(f.is_file() for f in src_dir.iterdir()) if src_dir.is_dir() else 0}개 파일)")
    print(f"Gemini 호출 기록: {config.llm_usage_dir()} (개발과 공유, 전체 상한 하나)")
    return 0


def create(confirm: bool) -> int:
    dev, _ = _urls()
    if not confirm:
        print("--yes가 없어 만들지 않았습니다. 먼저 plan으로 확인하세요.", file=sys.stderr)
        return 2
    if _exists(dev):
        print(f"{DEMO_DB}이(가) 이미 있습니다. 덮어쓰지 않습니다.", file=sys.stderr)
        return 2
    eng = create_engine(dev.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with eng.connect() as c:
            others = c.execute(text("SELECT count(*) FROM pg_stat_activity WHERE datname = :d AND pid <> pg_backend_pid()"),
                               {"d": dev.database}).scalar_one()
            if others:
                print(f"개발 DB에 연결 {others}개가 있어 복사할 수 없습니다(API 서버 등 종료 후 다시 실행).", file=sys.stderr)
                return 2
            c.execute(text(f'CREATE DATABASE "{DEMO_DB}" TEMPLATE "{dev.database}"'))
    finally:
        eng.dispose()
    src_dir = config.collector_settings().storage_dir / "attachments"
    dst_dir = DEMO_STORAGE / "attachments"
    dst_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    if src_dir.is_dir():
        for f in src_dir.iterdir():
            if f.is_file() and not (dst_dir / f.name).exists():
                shutil.copy2(f, dst_dir / f.name)
                copied += 1
    print(f"시연 DB {DEMO_DB} 생성, 첨부 {copied}개 복사(storage_demo/attachments).")
    return 0


def run(args: list[str]) -> int:
    if not args:
        print("실행할 모듈이 필요합니다(예: run backend.refresh.run --baseline).", file=sys.stderr)
        return 2
    dev, demo = _urls()
    if not _exists(dev):
        print(f"{DEMO_DB}이(가) 없습니다. 먼저 create를 실행하세요.", file=sys.stderr)
        return 2
    env = dict(os.environ, DATABASE_URL=demo.render_as_string(hide_password=False), STORAGE_DIR=str(DEMO_STORAGE),
               LLM_USAGE_DIR=str(config.llm_usage_dir()))
    return subprocess.call([sys.executable, "-m", *args], env=env, cwd=config.ROOT)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv.pop(0) if argv else "plan"
    if cmd == "plan":
        return plan()
    if cmd == "create":
        return create("--yes" in argv)
    if cmd == "run":
        return run(argv)
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
