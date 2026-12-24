import pytest
from fastapi.testclient import TestClient

from mock_site.app import create_app
from mock_site.data_store import DATA_DIR, NoticeStore


@pytest.fixture(scope="session")
def store():
    return NoticeStore(DATA_DIR, "base")


@pytest.fixture(scope="session")
def store_updated():
    return NoticeStore(DATA_DIR, "updated")


@pytest.fixture(scope="session")
def client(store):
    return TestClient(create_app(store))


@pytest.fixture(scope="session")
def client_updated(store_updated):
    return TestClient(create_app(store_updated))
