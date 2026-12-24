"""테스트 DB 보호 장치 단위 테스트(DB 불필요)."""

import pytest

from backend.tests.db_guard import (TestDatabaseNotConfigured, UnsafeTestDatabase, assert_connected_test_db,
                                    check_test_url)

DEV = "postgresql+psycopg://u:p@localhost:5432/contest_agent"
OK = "postgresql+psycopg://u:p@localhost:5432/contest_agent_test"


def test_ok():
    assert check_test_url(OK, DEV).database == "contest_agent_test"


def test_missing_url_skips():
    with pytest.raises(TestDatabaseNotConfigured):
        check_test_url(None, DEV)
    with pytest.raises(TestDatabaseNotConfigured):
        check_test_url("", DEV)


@pytest.mark.parametrize("bad", [
    DEV,                                                            # 개발 DB와 동일
    "postgresql+psycopg://u:p@127.0.0.1:5432/contest_agent",        # 호스트 표기만 다르고 같은 DB
    "postgresql+psycopg://u:p@localhost:5432/contest_agent_testing",  # _test로 끝나지 않음
    "postgresql+psycopg://u:p@localhost:5432/Contest_Test",         # 대문자
    "postgresql+psycopg://u:p@localhost:5432/",                     # DB 이름 없음
    "postgresql://u:p@localhost:5432/contest_agent_test",           # 드라이버 다름
])
def test_unsafe_urls_rejected(bad):
    with pytest.raises(UnsafeTestDatabase):
        check_test_url(bad, DEV)


def test_same_test_and_dev_name_rejected():
    same = "postgresql+psycopg://u:p@localhost:5432/x_test"
    with pytest.raises(UnsafeTestDatabase):
        check_test_url(same, "postgresql+psycopg://u:p@otherhost:5433/x_test")


class _FakeConn:
    def __init__(self, name):
        self.name = name

    def execute(self, *_a, **_k):
        name = self.name

        class R:
            def scalar_one(self):
                return name
        return R()


def test_current_database_must_match():
    assert_connected_test_db(_FakeConn("contest_agent_test"), "contest_agent_test")
    with pytest.raises(UnsafeTestDatabase):
        assert_connected_test_db(_FakeConn("contest_agent"), "contest_agent_test")
    with pytest.raises(UnsafeTestDatabase):
        assert_connected_test_db(_FakeConn("contest_agent_test"), "contest_agent")
