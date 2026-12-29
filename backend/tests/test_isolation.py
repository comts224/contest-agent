"""정답 데이터 분리·비밀 정보 보호 정적 검사(DB 불필요)."""

import re

import pytest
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


def test_collector_reads_only_http_never_mock_data_or_truth():
    """수집기는 가상 서버 원본 데이터·코드와 정답 데이터를 읽지 않고 HTTP 응답만 쓴다."""
    collector = BACKEND / "collector"
    banned_imports = re.compile(r"^\s*(from|import)\s+(mock_site|eval|tools)(\.|\s|$)", re.M)
    banned_text = ("notices.json", "mock_notices_truth", "mock_site/data", "mock_site\\\\data", "data_store",
                   "eval/truth", "tools/mock_data")
    files = list(collector.rglob("*.py"))
    assert files
    for path in files:
        src = path.read_text(encoding="utf-8")
        assert not banned_imports.search(src), path.name
        for t in banned_text:
            assert t not in src, (path.name, t)


def test_no_real_school_collector_registered():
    from backend.collector.sources import UnknownSource, build_source
    from backend.config import collector_settings

    with pytest.raises(UnknownSource):
        build_source("jbnu", collector_settings())
    assert not (BACKEND / "collector" / "sources" / "jbnu.py").exists()


def test_collector_settings_separate_fetch_and_public_urls(monkeypatch):
    from backend.config import collector_settings

    monkeypatch.setenv("MOCK_SITE_FETCH_BASE", "http://mock_site:8100")
    monkeypatch.setenv("MOCK_SITE_PUBLIC_BASE", "http://localhost:8100")
    monkeypatch.setenv("STORAGE_DIR", "storage")
    s = collector_settings()
    assert s.mock_site_fetch_base == "http://mock_site:8100" and s.mock_site_public_base == "http://localhost:8100"
    assert s.storage_dir.is_absolute() and s.storage_dir.name == "storage"


def test_parser_never_references_truth_or_mock_data():
    parser = BACKEND / "parser"
    banned_imports = re.compile(r"^\s*(from|import)\s+(mock_site|eval|tools)(\.|\s|$)", re.M)
    files = list(parser.rglob("*.py"))
    assert files
    for path in files:
        src = path.read_text(encoding="utf-8")
        assert not banned_imports.search(src), path.name
        for t in ("notices.json", "mock_notices_truth", "mock_site/data", "eval/truth", "tools/mock_data"):
            assert t not in src, (path.name, t)


def test_service_layers_do_not_import_collector_or_parser():
    """서비스 계층은 DB만 쓴다: db 패키지는 수집기·파서를 import하지 않는다."""
    for path in (BACKEND / "db").rglob("*.py"):
        src = path.read_text(encoding="utf-8")
        assert not re.search(r"^\s*(from|import)\s+backend\.(collector|parser)", src, re.M), path.name


def test_extractor_never_references_truth_mock_data_or_collection_code():
    """추출기는 DB의 공지·첨부 텍스트만 쓴다. 정답·가상 데이터 원본·수집기·파서를 참조하지 않는다."""
    extractor = BACKEND / "extractor"
    banned_imports = re.compile(r"^\s*(from|import)\s+(mock_site|eval|tools|backend\.collector|backend\.parser)"
                                r"(\.|\s|$)", re.M)
    files = list(extractor.rglob("*.py"))
    assert files
    for path in files:
        src = path.read_text(encoding="utf-8")
        assert not banned_imports.search(src), path.name
        for t in ("notices.json", "mock_notices_truth", "mock_site/data", "eval/truth", "tools/mock_data",
                  "persona_verdicts"):
            assert t not in src, (path.name, t)


def test_db_layer_does_not_import_extractor():
    for path in (BACKEND / "db").rglob("*.py"):
        assert not re.search(r"^\s*(from|import)\s+backend\.extractor", path.read_text(encoding="utf-8"), re.M)


def test_env_example_has_no_real_gemini_key():
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert re.search(r"^GEMINI_API_KEY=\s*$", example, re.M)
    assert not re.search(r"AIza[0-9A-Za-z_-]{10,}", example)


def test_agent_uses_only_db_and_llm_layers():
    """Agent(서비스 계층)는 DB·공용 LLM 계층만 쓴다. 수집기·파서·추출기·정답·가상 원본을 참조하지 않는다."""
    agent = BACKEND / "agent"
    banned_imports = re.compile(r"^\s*(from|import)\s+(mock_site|eval|tools|backend\.collector|backend\.parser|"
                                r"backend\.extractor|backend\.refresh|backend\.changes\.(detect|snapshot))(\.|\s|$)", re.M)
    files = list(agent.rglob("*.py"))
    assert files
    for path in files:
        src = path.read_text(encoding="utf-8")
        assert not banned_imports.search(src), path.name
        for t in ("notices.json", "mock_notices_truth", "mock_site/data", "eval/truth", "tools/mock_data",
                  "persona_verdicts"):
            assert t not in src, (path.name, t)


def test_agent_has_no_write_or_raw_sql():
    """Agent 코드에는 쓰기·임의 SQL이 없다(DB 수준에서도 읽기 전용 트랜잭션으로 막는다)."""
    banned = re.compile(r"(?<![.\w])(insert|update|delete)\s*\(|\b(session|db|s)\.(add|add_all|delete|merge|commit|flush)\(|"
                        r"\btext\s*\(|\.execute\(\s*[\"']|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|"
                        r"DROP\s+|ALTER\s+|TRUNCATE", re.I)
    for path in (BACKEND / "agent").rglob("*.py"):
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            assert not banned.search(code), (path.name, i, line)


def test_agent_tools_have_no_submit_or_send_capability():
    from backend.agent.controller import ALL_DECLARATIONS

    names = {d["name"] for d in ALL_DECLARATIONS}
    assert names == {"search_notices", "get_notice_detail", "check_eligibility", "set_user_profile", "final_answer"}
    for d in ALL_DECLARATIONS:
        assert not re.search(r"submit|apply_for|send|email|sql|query_db", d["name"], re.I)


def test_llm_client_disables_sdk_auto_function_calling_and_retry():
    src = (BACKEND / "llm" / "client.py").read_text(encoding="utf-8")
    assert src.count("AutomaticFunctionCallingConfig(disable=True)") >= 2
    assert "HttpRetryOptions(attempts=1)" in src


def test_api_uses_only_service_layers_and_has_no_writes():
    """서비스 API는 Agent·DB(읽기 전용)·설정·LLM만 쓴다. 수집기·파서·추출기·정답을 참조하지 않고 쓰기·임의 SQL이 없다."""
    api = BACKEND / "api"
    banned_imports = re.compile(r"^\s*(from|import)\s+(mock_site|eval|tools|backend\.collector|backend\.parser|"
                                r"backend\.extractor|backend\.refresh|backend\.changes\.(detect|snapshot))(\.|\s|$)", re.M)
    banned = re.compile(r"(?<![.\w])(insert|update|delete)\s*\(|\b(session|db|s)\.(add|add_all|delete|merge|commit|flush)\(|"
                        r"\btext\s*\(|\.execute\(|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|DROP\s+|ALTER\s+|TRUNCATE",
                        re.I)
    files = list(api.rglob("*.py"))
    assert files
    for path in files:
        src = path.read_text(encoding="utf-8")
        assert not banned_imports.search(src), path.name
        for t in ("notices.json", "mock_notices_truth", "mock_site/data", "eval/truth", "tools/mock_data"):
            assert t not in src, (path.name, t)
        for i, line in enumerate(src.splitlines(), 1):
            assert not banned.search(line.split("#", 1)[0]), (path.name, i, line)
    app_src = (api / "app.py").read_text(encoding="utf-8")
    assert "from backend.db.session import readonly_session as session_provider" in app_src


def test_change_layers_direction():
    """변경 감지(쓰기)는 서비스 계층을 import하지 않고, 통합 갱신만 쓰기 계층을 잇는다.
    Agent·API는 순수 함수인 backend.changes.signals만 쓸 수 있다(위 두 테스트에서 detect·snapshot·refresh import 금지)."""
    service = re.compile(r"^\s*(from|import)\s+(backend\.agent|backend\.api|eval|tools|mock_site)(\.|\s|$)", re.M)
    for pkg in ("changes", "refresh"):
        files = list((BACKEND / pkg).rglob("*.py"))
        assert files
        for path in files:
            src = path.read_text(encoding="utf-8")
            assert not service.search(src), path.name
            for t in ("mock_notices_truth", "eval/truth", "tools/mock_data", "mock_site/data"):
                assert t not in src, (path.name, t)
    signals = (BACKEND / "changes" / "signals.py").read_text(encoding="utf-8")
    assert not re.search(r"^\s*(from|import)\s+(sqlalchemy|backend\.db)", signals, re.M)
