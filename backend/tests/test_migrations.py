"""마이그레이션 왕복(downgrade base → upgrade head) 테스트.

파괴적 작업이므로 테스트 DB에서만 실행하며, 명령 직전마다 current_database()를 다시 확인한다.
"""

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text

from backend.db.models import Base
from backend.tests.conftest import alembic_config
from backend.tests.db_guard import assert_connected_test_db

APP_TABLES = {"sources", "notices", "attachments", "notice_meta", "crawl_runs"}


def _tables(conn):
    return set(inspect(conn).get_table_names())


def test_downgrade_and_upgrade_roundtrip(migrated, test_db_name):
    with migrated.begin() as conn:
        assert_connected_test_db(conn, test_db_name)
        command.downgrade(alembic_config(conn), "base")
    with migrated.connect() as conn:
        assert_connected_test_db(conn, test_db_name)
        assert not (_tables(conn) & APP_TABLES)
        assert conn.execute(text("SELECT count(*) FROM pg_extension WHERE extname='pg_trgm'")).scalar_one() == 0

    with migrated.begin() as conn:
        assert_connected_test_db(conn, test_db_name)
        command.upgrade(alembic_config(conn), "head")
    with migrated.connect() as conn:
        assert APP_TABLES <= _tables(conn)
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "0001"
        assert conn.execute(text("SELECT count(*) FROM pg_extension WHERE extname='pg_trgm'")).scalar_one() == 1
        row = conn.execute(text("SELECT is_mock FROM sources WHERE code='mock_site'")).one()
        assert row.is_mock is True


def test_models_match_migrations(migrated):
    """모델 정의와 마이그레이션 결과가 다르면(마이그레이션 누락) 실패한다."""
    with migrated.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata)
    assert diff == [], diff
