"""정답 데이터 분리·비밀 정보 보호 정적 검사(DB 불필요)."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"


def test_backend_never_references_truth_or_mock_source():
    for path in BACKEND.rglob("*.py"):
        if "tests" in path.parts:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith(("import ", "from ")):
                for banned in ("eval", "tools.mock_data", "tools"):
                    assert not re.match(rf"(from|import)\s+{re.escape(banned)}(\.|\s|$)", s), (path.name, s)
            assert "mock_notices_truth" not in line, (path.name, line)  # 정답 파일 경로 참조 금지


def test_env_is_ignored_and_example_has_no_real_secret():
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".env" in gitignore
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "change_me_local_only" in example


def test_alembic_ini_has_no_url_and_is_ascii():
    raw = (ROOT / "alembic.ini").read_bytes()
    raw.decode("ascii")  # cp949 환경에서도 읽히도록 ASCII만 허용
    assert b"sqlalchemy.url" not in raw and b"postgresql" not in raw
