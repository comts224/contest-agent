"""환경 설정 로드.

- 프로젝트 루트의 .env를 읽어 환경변수 기본값으로 쓴다(이미 설정된 환경변수가 우선).
- .env에는 실제 비밀번호가 들어 있으므로 커밋하지 않는다(.gitignore).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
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


@dataclass(frozen=True)
class CollectorSettings:
    """수집기 설정.

    - MOCK_SITE_FETCH_BASE: 수집기가 실제로 요청하는 내부 주소(로컬 http://127.0.0.1:8100,
      Docker 네트워크 안에서는 http://mock_site:8100). 이 주소의 host·port 밖은 요청하지 않는다.
    - MOCK_SITE_PUBLIC_BASE: DB에 저장하고 사용자에게 보여줄 원본 링크의 주소(http://localhost:8100).
      실행 환경이 달라도 URL이 같아야 중복 판단·분석 입력 해시가 흔들리지 않는다.
    - COLLECTOR_MIN_INTERVAL: 요청 사이 최소 간격(초). robots.txt Crawl-delay가 더 크면 그 값을 따른다.
    - STORAGE_DIR: 첨부 저장소 루트(기본 프로젝트의 storage/, Git 제외).
    """

    mock_site_fetch_base: str
    mock_site_public_base: str
    min_interval: float
    storage_dir: Path


def collector_settings() -> CollectorSettings:
    storage = Path(os.environ.get("STORAGE_DIR", ROOT / "storage"))
    if not storage.is_absolute():
        storage = ROOT / storage
    return CollectorSettings(
        mock_site_fetch_base=os.environ.get("MOCK_SITE_FETCH_BASE", "http://127.0.0.1:8100"),
        mock_site_public_base=os.environ.get("MOCK_SITE_PUBLIC_BASE", "http://localhost:8100"),
        min_interval=float(os.environ.get("COLLECTOR_MIN_INTERVAL", "1.0")),
        storage_dir=storage,
    )


DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


@dataclass(frozen=True)
class GeminiSettings:
    """Gemini 구조화 추출 설정(.env).

    - GEMINI_API_KEY: 비밀 값. 출력·로그에 남기지 않는다(repr에서도 가린다).
    - GEMINI_MODEL: 모델 ID(기본 gemini-3.5-flash-lite: 안정판, 무료 등급, 구조화 출력 지원).
    - GEMINI_TIMEOUT: 요청 1회 제한 시간(초). 재시도는 3회(총 4회 시도), 429·5xx·타임아웃만.
    - GEMINI_MIN_INTERVAL: 요청 사이 최소 간격(초). 무료 등급 분당 한도 보호.
    - GEMINI_MAX_CALLS_PER_RUN: 실행 1회당 API 요청 상한(재시도 포함).
    - GEMINI_CALL_BUDGET: 이번 단계 전체 API 요청 상한. 사용 기록(storage/llm_calls.jsonl)으로 센다.
    """

    api_key: str | None
    model: str
    timeout: float
    min_interval: float
    max_calls_per_run: int
    call_budget: int
    usage_log: Path

    def __repr__(self) -> str:  # API 키 노출 방지
        return (f"GeminiSettings(api_key={'set' if self.api_key else 'missing'}, model={self.model!r}, "
                f"timeout={self.timeout}, min_interval={self.min_interval}, "
                f"max_calls_per_run={self.max_calls_per_run}, call_budget={self.call_budget})")


def gemini_settings() -> GeminiSettings:
    return GeminiSettings(
        api_key=os.environ.get("GEMINI_API_KEY") or None,
        model=os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL,
        timeout=float(os.environ.get("GEMINI_TIMEOUT", "60")),
        min_interval=float(os.environ.get("GEMINI_MIN_INTERVAL", "4.5")),
        max_calls_per_run=int(os.environ.get("GEMINI_MAX_CALLS_PER_RUN", "40")),
        call_budget=int(os.environ.get("GEMINI_CALL_BUDGET", "100")),
        usage_log=collector_settings().storage_dir / "llm_calls.jsonl",
    )
