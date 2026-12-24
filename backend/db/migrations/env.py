"""Alembic 실행 환경."""

from __future__ import annotations

from logging.config import fileConfig

from alembic import context

from backend import config as app_config
from backend.db.models import Base
from backend.db.session import make_engine

cfg = context.config
if cfg.config_file_name is not None and not cfg.attributes.get("skip_logging"):
    fileConfig(cfg.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _url() -> str:
    return (cfg.attributes.get("url")
            or context.get_x_argument(as_dictionary=True).get("url")
            or app_config.database_url())


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True,
                      dialect_opts={"paramstyle": "named"}, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = cfg.attributes.get("connection")
    if connection is not None:  # 테스트에서 이미 검증된 연결을 넘긴 경우
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()
        return
    engine = make_engine(_url())
    with engine.connect() as conn:
        context.configure(connection=conn, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
