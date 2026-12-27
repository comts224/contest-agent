"""엔진·세션 생성 (SQLAlchemy 2.x + psycopg 3, 동기 방식)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine, text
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


@contextmanager
def readonly_session(engine: Engine | None = None) -> Iterator[Session]:
    """읽기 전용 세션: 트랜잭션 시작 직후 SET TRANSACTION READ ONLY를 걸어 PostgreSQL이 모든 쓰기를 거부한다.
    끝나면 항상 rollback한다(서비스 계층·Agent용)."""
    eng = engine or get_engine()
    s = Session(bind=eng)
    try:
        s.execute(text("SET TRANSACTION READ ONLY"))
        yield s
    finally:
        s.rollback()
        s.close()
