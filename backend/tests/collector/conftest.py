"""수집기 테스트 준비.

- 가상 서버를 테스트 전용 임시 포트(127.0.0.1)로 직접 띄운다. 8100·Docker 서버와는 무관.
  robots.txt의 Crawl-delay는 테스트 서버에서만 0으로 한다(MOCK_CRAWL_DELAY=0, 크롤러는 항상 robots를 따름).
- DB는 상위 conftest의 테스트 DB 보호 장치를 그대로 쓴다. 각 테스트는 바깥 트랜잭션 안에서 실행되며,
  수집기의 공지 단위 커밋은 SAVEPOINT 커밋이 되고 테스트가 끝나면 모두 되돌린다.
- 테스트 코드는 시나리오 준비·결과 비교를 위해 가상 서버 데이터를 읽을 수 있다(수집기 코드는 읽지 않음).
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import httpx
import pytest
import uvicorn
from sqlalchemy.orm import Session

from backend.collector.http import FetchLimits
from backend.collector.pipeline import run_collection
from backend.collector.sources import build_source
from backend.collector.storage import AttachmentStore
from backend.config import CollectorSettings
from backend.db.repository import KST
from backend.tests.db_guard import assert_connected_test_db

ROOT = Path(__file__).resolve().parents[3]
MOCK_DATA = ROOT / "mock_site" / "data"
PUBLIC_BASE = "http://localhost:8100"
FAST = FetchLimits(backoff=(0.0, 0.0, 0.0))  # 재시도 대기만 0(재시도 횟수·크기·타임아웃 정책은 그대로)


@contextmanager
def mock_server(data_dir: Path = MOCK_DATA, scenario: str = "base", crawl_delay: str = "0"):
    from mock_site.app import create_app
    from mock_site.data_store import NoticeStore

    old = os.environ.get("MOCK_CRAWL_DELAY")
    os.environ["MOCK_CRAWL_DELAY"] = crawl_delay
    try:
        app = create_app(NoticeStore(data_dir, scenario))
    finally:
        if old is None:
            os.environ.pop("MOCK_CRAWL_DELAY", None)
        else:
            os.environ["MOCK_CRAWL_DELAY"] = old
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("테스트용 가상 서버 시작 실패")
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(10)
        sock.close()


@pytest.fixture
def data_copy(tmp_path):
    """가상 서버 데이터의 임시 사본(시나리오 변형용). 원본은 건드리지 않는다."""
    dst = tmp_path / "mockdata"
    shutil.copytree(MOCK_DATA, dst)
    return dst


def edit_notices(data_dir: Path, fn) -> None:
    p = data_dir / "notices.json"
    items = json.loads(p.read_text(encoding="utf-8"))
    fn({n["id"]: n for n in items})
    p.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


class FaultTransport(httpx.BaseTransport):
    """실제 서버로 전달하되 지정 경로에 장애를 주입하고 요청 기록을 남기는 테스트용 transport."""

    def __init__(self):
        self.inner = httpx.HTTPTransport()
        self.requests: list[httpx.URL] = []
        self.faults: dict[str, list] = {}       # path -> [status | "timeout" | None(정상), ...] 소진되면 정상
        self.always: dict[str, int] = {}        # path -> 항상 이 상태 코드
        self.rewrite: dict[str, callable] = {}  # path -> html 변환 함수

    def handle_request(self, request):
        self.requests.append(request.url)
        path = request.url.path
        if path in self.always:
            return httpx.Response(self.always[path], request=request)
        queue = self.faults.get(path)
        if queue:
            f = queue.pop(0)
            if f == "timeout":
                raise httpx.ReadTimeout("injected", request=request)
            if f is not None:
                return httpx.Response(f, request=request)
        resp = self.inner.handle_request(request)
        if path in self.rewrite:
            resp.read()
            body = self.rewrite[path](resp.content.decode("utf-8"))
            headers = {k: v for k, v in resp.headers.items() if k.lower() not in ("content-length", "content-encoding")}
            return httpx.Response(resp.status_code, headers=headers, content=body.encode("utf-8"), request=request)
        return resp


@pytest.fixture
def session_factory(migrated, test_db_name):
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


@pytest.fixture
def storage(tmp_path):
    return AttachmentStore(tmp_path / "storage")


@pytest.fixture
def collect(session_factory, storage):
    """collect(base_url, at=datetime, transport=None, enabled=[...]) -> (report, source)"""

    def _run(base_url: str, *, at: datetime | None = None, transport=None, enabled=("mock_site",),
             limits: FetchLimits = FAST, min_interval: float = 0.0):
        settings = CollectorSettings(base_url, PUBLIC_BASE, min_interval, storage.root)
        kw = {"limits": limits}
        if transport is not None:
            kw["transport"] = transport
        source = build_source("mock_site", settings, **kw)
        try:
            report = run_collection(session_factory, source, storage, enabled_sources=list(enabled),
                                    now=(lambda: at) if at else None)
        finally:
            source.fetcher.close()
        return report, source

    return _run


T1 = datetime(2026, 12, 26, 9, 0, tzinfo=KST)
T2 = datetime(2026, 12, 27, 9, 0, tzinfo=KST)
T3 = datetime(2026, 12, 28, 9, 0, tzinfo=KST)
