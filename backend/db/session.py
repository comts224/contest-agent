"""엔진·세션 생성 (SQLAlchemy 2.x + psycopg 3, 동기 방식)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from backend import config

SESSION_TIMEZONE = "Asia/Seoul"


def make_engine(url: str | None = None, **kwargs) -> Engine:
    url = url or config.database_url()
    if not url.startswith("postgresql+psycopg://"):
        raise ValueError("DATABASE_URL은 postgresql+psycopg:// 형식이어야 합니다.")
    return create_engine(url, pool_pre_ping=True,
                         connect_args={"options": f"-c timezone={SESSION_TIMEZONE}"}, **kwargs)


_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    global _engine, _SessionLocal
    if _engine is None:
        _engine = make_engine()
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


@contextmanager
def session_scope() -> Iterator[Session]:
    """작업 단위 세션: 정상 종료 시 commit, 예외 시 rollback."""
    get_engine()
    assert _SessionLocal is not None
    s = _SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()
