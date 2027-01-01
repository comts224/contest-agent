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
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == _head()
        assert conn.execute(text("SELECT count(*) FROM pg_extension WHERE extname='pg_trgm'")).scalar_one() == 1
        row = conn.execute(text("SELECT is_mock FROM sources WHERE code='mock_site'")).one()
        assert row.is_mock is True


def _head() -> str:
    from alembic.script import ScriptDirectory

    return ScriptDirectory.from_config(alembic_config(None)).get_current_head()


def _columns(conn, table: str) -> set[str]:
    return {r[0] for r in conn.execute(text(
        "SELECT column_name FROM information_schema.columns WHERE table_name = :t"), {"t": table})}


def test_parser_step_roundtrip(migrated, test_db_name):
    assert _head() == "0004"
    with migrated.begin() as conn:
        assert_connected_test_db(conn, test_db_name)
        command.downgrade(alembic_config(conn), "0001")
    with migrated.connect() as conn:
        assert_connected_test_db(conn, test_db_name)
        assert "parser_version" not in _columns(conn, "attachments")
    with migrated.begin() as conn:
        assert_connected_test_db(conn, test_db_name)
        command.upgrade(alembic_config(conn), "head")
    with migrated.connect() as conn:
        assert "parser_version" in _columns(conn, "attachments")
        names = {r[0] for r in conn.execute(text(
            "SELECT conname FROM pg_constraint WHERE conrelid = 'attachments'::regclass AND contype = 'c'"))}
        assert {"ck_attachments_parse_pending_clean", "ck_attachments_parse_done_recorded",
                "ck_attachments_parse_text_when_extracted", "ck_attachments_parse_no_text_when_failed",
                "ck_attachments_parse_reason_required", "ck_attachments_parse_ok_no_reason"} <= names


def test_models_match_migrations(migrated):
    """모델 정의와 마이그레이션 결과가 다르면(마이그레이션 누락) 실패한다."""
    with migrated.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata)
    assert diff == [], diff


def test_extraction_fields_step_roundtrip(migrated, test_db_name):
    new_cols = {"summary", "apply_method", "conflicts", "field_status", "model", "prompt_version", "usage"}
    with migrated.begin() as conn:
        assert_connected_test_db(conn, test_db_name)
        command.downgrade(alembic_config(conn), "0002")
    with migrated.connect() as conn:
        assert_connected_test_db(conn, test_db_name)
        assert not (new_cols & _columns(conn, "notice_meta"))
    with migrated.begin() as conn:
        assert_connected_test_db(conn, test_db_name)
        command.upgrade(alembic_config(conn), "head")
    with migrated.connect() as conn:
        assert new_cols <= _columns(conn, "notice_meta")
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "0004"


CHANGE_TABLES = {"refresh_runs", "notice_snapshots", "notice_changes"}


def test_change_detection_step_roundtrip(migrated, test_db_name):
    with migrated.begin() as conn:
        assert_connected_test_db(conn, test_db_name)
        command.downgrade(alembic_config(conn), "0003")
    with migrated.connect() as conn:
        assert_connected_test_db(conn, test_db_name)
        assert not (CHANGE_TABLES & _tables(conn))
        assert APP_TABLES <= _tables(conn)  # 기존 테이블은 그대로
    with migrated.begin() as conn:
        assert_connected_test_db(conn, test_db_name)
        command.upgrade(alembic_config(conn), "head")
    with migrated.connect() as conn:
        assert CHANGE_TABLES <= _tables(conn)
        names = {r[0] for r in conn.execute(text(
            "SELECT conname FROM pg_constraint WHERE conrelid = 'notice_changes'::regclass"))}
        assert {"uq_notice_changes_notice_id_fingerprint", "ck_notice_changes_updated_has_changes",
                "ck_notice_changes_change_type"} <= names
