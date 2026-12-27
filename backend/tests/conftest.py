"""DB 테스트 준비.

- 테스트는 TEST_DATABASE_URL의 테스트 DB만 사용한다(DATABASE_URL로는 연결하지 않는다).
- 보호 조건을 통과하지 못하면: 미설정이면 건너뛰고, 안전하지 않으면 오류로 보고한다.
- PostgreSQL에 연결할 수 없으면 DB 테스트를 건너뛴다(기존 테스트에는 영향 없음).
- 테스트 DB가 없으면 만든 뒤 마이그레이션(head)을 적용한다.
- 각 테스트는 트랜잭션 안에서 실행하고 끝나면 되돌린다.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from backend import config
from backend.db.session import make_engine
from backend.tests.db_guard import (TestDatabaseNotConfigured, UnsafeTestDatabase, assert_connected_test_db,
                                    check_test_url)

ROOT = Path(__file__).resolve().parents[2]


def alembic_config(connection):
    from alembic.config import Config

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.attributes["connection"] = connection
    cfg.attributes["skip_logging"] = True
    return cfg


@pytest.fixture(scope="session")
def test_db_url():
    try:
        return check_test_url(config.test_database_url(), os.environ.get("DATABASE_URL"))
    except TestDatabaseNotConfigured as e:
        pytest.skip(str(e))
    except UnsafeTestDatabase as e:
        pytest.fail(f"[DB 테스트 중단] {e}", pytrace=False)



@pytest.fixture(scope="session")
def test_db_name(test_db_url):
    return test_db_url.database


@pytest.fixture(scope="session")
def engine(test_db_url, test_db_name):
    # 테스트 DB가 없으면 만든다(관리용 postgres DB에 접속, 이름은 보호 조건으로 검증된 값만 사용).
    admin = make_engine(test_db_url.set(database="postgres").render_as_string(hide_password=False),
                        isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as c:
            exists = c.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": test_db_name}).first()
            if not exists:
                c.execute(text(f'CREATE DATABASE "{test_db_name}"'))
    except OperationalError as e:
        pytest.skip(f"PostgreSQL에 연결할 수 없음: {e.orig.__class__.__name__}")
    finally:
        admin.dispose()

    eng = make_engine(test_db_url.render_as_string(hide_password=False))
    with eng.connect() as c:
        try:
            assert_connected_test_db(c, test_db_name)
        except UnsafeTestDatabase as e:
            pytest.fail(f"[DB 테스트 중단] {e}", pytrace=False)
    yield eng
    eng.dispose()


@pytest.fixture(scope="session")
def migrated(engine, test_db_name):
    from alembic import command

    with engine.begin() as conn:
        assert_connected_test_db(conn, test_db_name)
        command.upgrade(alembic_config(conn), "head")
    return engine


@pytest.fixture
def db(migrated, test_db_name):
    """테스트마다 트랜잭션을 열고 끝나면 되돌린다."""
    conn = migrated.connect()
    outer = conn.begin()
    assert_connected_test_db(conn, test_db_name)
    s = Session(bind=conn, join_transaction_mode="create_savepoint")
    try:
        yield s
    finally:
        s.close()
        outer.rollback()
        conn.close()


@pytest.fixture
def session_factory(migrated, test_db_name):
    """공지·첨부 단위로 커밋하는 코드(수집기·파서)용. 커밋은 SAVEPOINT 커밋이 되고 테스트 후 모두 되돌린다."""
    conn = migrated.connect()
    outer = conn.begin()
    assert_connected_test_db(conn, test_db_name)

    def factory():
        return Session(bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False)

    try:
        yield factory
    finally:
        outer.rollback()
        conn.close()


@pytest.fixture(autouse=True)
def _no_real_gemini(request, monkeypatch):
    """테스트는 실제 Gemini API를 부르지 않는다. RUN_LIVE_GEMINI=1이고 live 표시가 있는 테스트만 예외."""
    if os.environ.get("RUN_LIVE_GEMINI") == "1" and request.node.get_closest_marker("live_gemini"):
        return
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    from backend.llm import client as llm

    def blocked(self, *a, **k):
        raise AssertionError("테스트에서 실제 Gemini 호출 시도")

    # 실제 SDK 클라이언트 생성(_client)을 막으면 _sdk_send·_sdk_chat 모두 네트워크에 닿지 않는다.
    # _sdk_chat은 변환 로직을 가짜 클라이언트로 시험할 수 있도록 남겨 둔다.
    for name in ("_sdk_send", "_client"):
        monkeypatch.setattr(llm.GeminiClient, name, blocked)

