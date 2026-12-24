"""환경 설정 로드.

- 프로젝트 루트의 .env를 읽어 환경변수 기본값으로 쓴다(이미 설정된 환경변수가 우선).
- .env에는 실제 비밀번호가 들어 있으므로 커밋하지 않는다(.gitignore).
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ENABLED_SOURCES = "mock_site"


def load_env_file(path: Path = ROOT / ".env") -> None:
    """KEY=VALUE 형식의 단순 .env 로더(따옴표·주석 지원). 기존 환경변수는 덮어쓰지 않는다."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


load_env_file()


def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL이 설정되지 않았습니다(.env 확인).")
    return url


def test_database_url() -> str | None:
    return os.environ.get("TEST_DATABASE_URL") or None


def enabled_sources() -> list[str]:
    """ENABLED_SOURCES: 서비스 검색과 수집기가 다룰 출처(sources.code) 목록. 쉼표로 구분.

    - 이 값이 검색·수집 대상의 유일한 스위치다(DB에는 enabled 컬럼을 두지 않는다).
    - 서비스 조회는 항상 이 목록으로 필터링하여 가상/실제 데이터가 섞이지 않게 한다.
    - sources.is_mock은 '가상 데이터' 표시용이며 대상 선택에는 쓰지 않는다.
    """
    raw = os.environ.get("ENABLED_SOURCES", DEFAULT_ENABLED_SOURCES)
    items = [x.strip() for x in raw.split(",") if x.strip()]
    if not items:
        raise RuntimeError("ENABLED_SOURCES가 비어 있습니다.")
    return items
