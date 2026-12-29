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


def llm_usage_dir() -> Path:
    """Gemini 호출 기록(상한 계산) 폴더. LLM_USAGE_DIR가 없으면 STORAGE_DIR.
    시연 DB처럼 첨부 저장소를 따로 쓸 때도 이 값을 같게 두어 전체 호출 상한이 하나로 계산되게 한다."""
    v = os.environ.get("LLM_USAGE_DIR")
    return Path(v) if v else collector_settings().storage_dir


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
        usage_log=llm_usage_dir() / "llm_calls.jsonl",
    )


# ── AI Agent ────────────────────────────────────────────────────────────────

DEFAULT_REFERENCE_DATE = "2026-12-28"
DEFAULT_REFERENCE_TIME = "12:00"
SCHOOL_NAMES_DEFAULT = "가상대학교,본교"


@dataclass(frozen=True)
class AgentSettings:
    """AI Agent 설정(.env). API 키는 GEMINI_API_KEY를 함께 쓰고, 호출 상한·사용 기록은 추출 단계와 따로 센다.

    - AGENT_MODEL: Agent 모델 ID(기본 gemini-3.5-flash-lite).
    - AGENT_REQUEST_TIMEOUT: LLM 요청 1회 제한(초, 30). AGENT_TURN_TIMEOUT: 질문 1회 전체 제한(초, 60).
    - AGENT_MAX_LLM_CALLS_PER_TURN(6) / AGENT_MAX_TOOL_CALLS_PER_TURN(8): 질문 1회당 상한.
    - AGENT_MAX_CALLS_PER_RUN(40) / AGENT_CALL_BUDGET(80): 실행 1회·Agent 단계 전체 API 요청 상한(재시도·연결 확인 포함).
      storage/agent_calls.jsonl에 요청 전 기록하므로 재시작해도 이어서 센다.
    - SERVICE_CLOCK: real(실제 현재 시각, Asia/Seoul) | demo(REFERENCE_DATE + REFERENCE_TIME, 기본 2026-12-28 12:00).
    - AGENT_SCHOOL_NAMES: 지원 자격의 '본교' 표기(가상 데이터는 '가상대학교').
    """

    api_key: str | None
    model: str
    request_timeout: float
    turn_timeout: float
    min_interval: float
    max_llm_calls_per_turn: int
    max_tool_calls_per_turn: int
    max_calls_per_run: int
    call_budget: int
    usage_log: Path
    clock_mode: str
    reference_date: str
    reference_time: str
    school_names: tuple[str, ...]

    def __repr__(self) -> str:  # API 키 노출 방지
        return (f"AgentSettings(api_key={'set' if self.api_key else 'missing'}, model={self.model!r}, "
                f"clock={self.clock_mode}, max_calls_per_run={self.max_calls_per_run}, "
                f"call_budget={self.call_budget})")


def agent_settings() -> AgentSettings:
    mode = (os.environ.get("SERVICE_CLOCK") or "demo").strip().lower()
    if mode not in ("real", "demo"):
        raise RuntimeError("SERVICE_CLOCK은 real 또는 demo여야 합니다.")
    names = tuple(n.strip() for n in (os.environ.get("AGENT_SCHOOL_NAMES") or SCHOOL_NAMES_DEFAULT).split(",")
                  if n.strip())
    return AgentSettings(
        api_key=os.environ.get("GEMINI_API_KEY") or None,
        model=os.environ.get("AGENT_MODEL") or DEFAULT_GEMINI_MODEL,
        request_timeout=float(os.environ.get("AGENT_REQUEST_TIMEOUT", "30")),
        turn_timeout=float(os.environ.get("AGENT_TURN_TIMEOUT", "60")),
        min_interval=float(os.environ.get("GEMINI_MIN_INTERVAL", "4.5")),
        max_llm_calls_per_turn=int(os.environ.get("AGENT_MAX_LLM_CALLS_PER_TURN", "6")),
        max_tool_calls_per_turn=int(os.environ.get("AGENT_MAX_TOOL_CALLS_PER_TURN", "8")),
        max_calls_per_run=int(os.environ.get("AGENT_MAX_CALLS_PER_RUN", "40")),
        call_budget=int(os.environ.get("AGENT_CALL_BUDGET", "80")),
        usage_log=llm_usage_dir() / "agent_calls.jsonl",
        clock_mode=mode,
        reference_date=os.environ.get("REFERENCE_DATE") or DEFAULT_REFERENCE_DATE,
        reference_time=os.environ.get("REFERENCE_TIME") or DEFAULT_REFERENCE_TIME,
        school_names=names or ("본교",),
    )


@dataclass(frozen=True)
class ApiSettings:
    """서비스 API(FastAPI) 설정.

    - API_HOST(127.0.0.1) / API_PORT(8200): 이 PC에서만 접속.
    - API_CORS_ORIGINS: 허용할 화면 주소(쉼표 구분, 기본 React 개발 서버 5273).
    - API_SESSION_TTL(7200초) / API_MAX_SESSIONS(200): 세션 메모리 보관 시간·최대 수(DB·파일 저장 없음).
    - API_MAX_CONCURRENT_CHATS(2): 동시에 처리할 질문 수. API_MAX_MESSAGE_CHARS(500): 질문 길이.
    - AGENT_LIVE: 1일 때만 질문 API가 실제 Gemini를 호출한다(기본 꺼짐).
    """

    host: str
    port: int
    cors_origins: tuple[str, ...]
    session_ttl: float
    max_sessions: int
    max_concurrent_chats: int
    max_message_chars: int
    agent_live: bool


def api_settings() -> ApiSettings:
    origins = os.environ.get("API_CORS_ORIGINS") or "http://localhost:5273,http://127.0.0.1:5273"
    return ApiSettings(
        host=os.environ.get("API_HOST") or "127.0.0.1",
        port=int(os.environ.get("API_PORT", "8200")),
        cors_origins=tuple(o.strip() for o in origins.split(",") if o.strip()),
        session_ttl=float(os.environ.get("API_SESSION_TTL", "7200")),
        max_sessions=int(os.environ.get("API_MAX_SESSIONS", "200")),
        max_concurrent_chats=int(os.environ.get("API_MAX_CONCURRENT_CHATS", "2")),
        max_message_chars=int(os.environ.get("API_MAX_MESSAGE_CHARS", "500")),
        agent_live=(os.environ.get("AGENT_LIVE") or "").strip() == "1",
    )
