"""테스트 DB 보호 장치.

DB 테스트(특히 downgrade·삭제)는 개발 DB에서 절대 실행되면 안 된다. 다음을 모두 만족해야 실행한다.
  1) TEST_DATABASE_URL이 설정되어 있고 postgresql+psycopg 형식이다.
  2) DB 이름이 `_test`로 끝난다(영문 소문자·숫자·밑줄만).
  3) DATABASE_URL과 DB 이름이 다르다(호스트 표기가 달라도 같은 서버일 수 있으므로 이름으로 비교).
  4) 실제 연결 후 SELECT current_database() 결과가 기대한 테스트 DB 이름과 같다.
     파괴적 작업 직전에는 4)를 매번 다시 확인한다.
"""

from __future__ import annotations

import re

from sqlalchemy import Connection, text
from sqlalchemy.engine import URL, make_url

TEST_DB_NAME_RE = re.compile(r"^[a-z0-9_]+_test$")


class TestDatabaseNotConfigured(Exception):
    """TEST_DATABASE_URL 미설정: DB 테스트를 건너뛴다."""

    __test__ = False  # pytest가 테스트 클래스로 수집하지 않도록


class UnsafeTestDatabase(Exception):
    """테스트 DB 설정이 안전하지 않음: DB 테스트를 실행하지 않고 오류로 보고한다."""


def check_test_url(test_url: str | None, dev_url: str | None) -> URL:
    if not test_url:
        raise TestDatabaseNotConfigured("TEST_DATABASE_URL이 설정되지 않았습니다.")
    t = make_url(test_url)
    if t.drivername != "postgresql+psycopg":
        raise UnsafeTestDatabase(f"TEST_DATABASE_URL 드라이버가 postgresql+psycopg가 아님: {t.drivername}")
    if not t.database or not TEST_DB_NAME_RE.fullmatch(t.database):
        raise UnsafeTestDatabase(f"테스트 DB 이름은 _test로 끝나야 함: {t.database!r}")
    if dev_url:
        d = make_url(dev_url)
        if d.database == t.database:
            raise UnsafeTestDatabase(f"테스트 DB와 개발 DB의 이름이 같음: {t.database!r}")
    return t


def assert_connected_test_db(conn: Connection, expected: str) -> None:
    actual = conn.execute(text("SELECT current_database()")).scalar_one()
    if actual != expected or not TEST_DB_NAME_RE.fullmatch(actual or ""):
        raise UnsafeTestDatabase(f"연결된 DB가 테스트 DB가 아님: 기대={expected!r}, 실제={actual!r}")
