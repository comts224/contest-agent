"""SafeFetcher 단위 테스트(가짜 응답 transport, 네트워크·DB 불필요)."""

from __future__ import annotations

import httpx
import pytest

from backend.collector.base import FetchError
from backend.collector.http import FetchLimits, SafeFetcher

BASE = "http://mock.test:8100"
ROBOTS = "User-agent: *\nAllow: /\nDisallow: /admin\nCrawl-delay: 0\n"


class Fake:
    """경로별 응답 목록을 순서대로 돌려주는 가짜 서버. 호출 기록을 남긴다."""

    def __init__(self, routes: dict, robots: str | int = ROBOTS):
        self.routes = {k: list(v) if isinstance(v, list) else [v] for k, v in routes.items()}
        self.robots = robots
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(str(request.url))
        if request.url.path == "/robots.txt":
            if isinstance(self.robots, int):
                return httpx.Response(self.robots)
            return httpx.Response(200, text=self.robots)
        key = request.url.host + request.url.path if request.url.host != "mock.test" else request.url.path
        queue = self.routes.get(key)
        if not queue:
            return httpx.Response(404)
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        return item


def make(routes=None, *, robots=ROBOTS, limits=FetchLimits(), min_interval=0.0, clock=None):
    fake = Fake(routes or {}, robots)
    sleeps: list[float] = []
    kw = {"clock": clock} if clock else {}
    f = SafeFetcher(BASE, transport=httpx.MockTransport(fake), limits=limits, min_interval=min_interval,
                    sleep=sleeps.append, **kw)
    return f, fake, sleeps


def ok(text="<html>ok</html>", **kw):
    return httpx.Response(200, text=text, **kw)


def test_retry_semantics_total_attempts_is_one_plus_retries():
    assert FetchLimits().max_retries == 3 and FetchLimits().max_attempts == 4


def test_requires_robots_first():
    f, fake, _ = make({"/a": ok()})
    with pytest.raises(RuntimeError):
        f.get_text(BASE + "/a")
    assert fake.calls == []


def test_external_url_is_never_requested():
    f, fake, _ = make()
    f.load_robots()
    for url in ("https://www.jbnu.ac.kr/web/news/notice/sub01.do", "http://mock.test:9999/a",
                "https://mock.test:8100/a", "http://evil.example/x"):
        with pytest.raises(FetchError) as e:
            f.get_text(url)
        assert e.value.kind == "blocked_url" and e.value.attempts == 0
    assert fake.calls == [BASE + "/robots.txt"]


def test_redirect_inside_allowed_followed_outside_blocked():
    f, fake, _ = make({
        "/old": httpx.Response(302, headers={"location": "/new"}),
        "/new": ok("moved"),
        "/out": httpx.Response(302, headers={"location": "https://www.jbnu.ac.kr/"}),
    })
    f.load_robots()
    assert f.get_text(BASE + "/old").text == "moved"
    with pytest.raises(FetchError) as e:
        f.get_text(BASE + "/out")
    assert e.value.kind == "blocked_url"
    assert not any("jbnu" in c for c in fake.calls)


def test_redirect_loop_limited():
    f, _, _ = make({"/loop": httpx.Response(302, headers={"location": "/loop"})})
    f.load_robots()
    with pytest.raises(FetchError) as e:
        f.get_text(BASE + "/loop")
    assert e.value.kind == "redirect"


def test_robots_disallow_and_crawl_delay():
    t = [0.0]
    f, fake, sleeps = make({"/a": ok(), "/admin/x": ok()},
                           robots="User-agent: *\nDisallow: /admin\nCrawl-delay: 2\n", clock=lambda: t[0])
    f.load_robots()
    assert f.delay == 2.0
    with pytest.raises(FetchError) as e:
        f.get_text(BASE + "/admin/x")
    assert e.value.kind == "robots_disallowed"
    assert BASE + "/admin/x" not in fake.calls
    f.get_text(BASE + "/a")
    f.get_text(BASE + "/a")
    assert sleeps == [2.0, 2.0]  # robots 다음 요청과 그다음 요청 앞에서 각각 2초 대기


def test_min_interval_larger_than_crawl_delay_wins():
    f, _, _ = make(min_interval=1.5)
    f.load_robots()
    assert f.delay == 1.5


def test_robots_404_means_no_restriction_but_5xx_stops():
    f, _, _ = make({"/a": ok()}, robots=404)
    f.load_robots()
    assert f.get_text(BASE + "/a").text
    f2, _, _ = make(robots=503, limits=FetchLimits(backoff=(0, 0, 0)))
    with pytest.raises(FetchError) as e:
        f2.load_robots()
    assert e.value.kind == "robots_unavailable"


def test_retry_then_success_with_backoff():
    f, fake, sleeps = make({"/a": [httpx.Response(503), httpx.ReadTimeout("t"), ok("fine")]})
    f.load_robots()
    got = f.get_text(BASE + "/a")
    assert got.text == "fine" and got.attempts == 3
    assert sleeps == [1.0, 2.0]


def test_gives_up_after_four_attempts():
    f, fake, sleeps = make({"/a": httpx.Response(500)})
    f.load_robots()
    with pytest.raises(FetchError) as e:
        f.get_text(BASE + "/a")
    assert e.value.kind == "http_status" and e.value.attempts == 4 and e.value.status == 500
    assert fake.calls.count(BASE + "/a") == 4 and sleeps == [1.0, 2.0, 4.0]
    assert "총 4회 시도" in e.value.message


def test_connection_error_retried():
    f, fake, _ = make({"/a": httpx.ConnectError("refused")})
    f.load_robots()
    with pytest.raises(FetchError) as e:
        f.get_text(BASE + "/a")
    assert e.value.kind == "connection" and fake.calls.count(BASE + "/a") == 4


def test_4xx_not_retried():
    f, fake, sleeps = make({"/a": httpx.Response(404)})
    f.load_robots()
    with pytest.raises(FetchError) as e:
        f.get_text(BASE + "/a")
    assert e.value.attempts == 1 and fake.calls.count(BASE + "/a") == 1 and sleeps == []


def test_429_respects_retry_after_with_cap():
    f, _, sleeps = make({"/a": [httpx.Response(429, headers={"retry-after": "5"}),
                                httpx.Response(429, headers={"retry-after": "999"}), ok()]})
    f.load_robots()
    f.get_text(BASE + "/a")
    assert sleeps == [5.0, 30.0]


def test_html_size_limit_by_header_and_by_stream():
    small = FetchLimits(max_html_bytes=100)
    f, _, _ = make({"/big": ok("x" * 101), "/stream": httpx.Response(200, content=iter([b"x" * 60, b"x" * 60]))},
                   limits=small)
    f.load_robots()
    for path in ("/big", "/stream"):
        with pytest.raises(FetchError) as e:
            f.get_text(BASE + path)
        assert e.value.kind == "too_large" and e.value.attempts == 1


def test_download_hashes_and_cleans_temp_on_failure(tmp_path):
    import hashlib

    data = b"%PDF-1.4 test"
    limits = FetchLimits(max_attachment_bytes=50, backoff=(0, 0, 0))
    f, _, _ = make({"/f.pdf": httpx.Response(200, content=data),
                    "/big.pdf": httpx.Response(200, content=b"x" * 51),
                    "/err.pdf": httpx.Response(503)}, limits=limits)
    f.load_robots()
    got = f.download_to(BASE + "/f.pdf", tmp_path)
    assert got.sha256 == hashlib.sha256(data).hexdigest() and got.size_bytes == len(data)
    assert got.tmp_path.read_bytes() == data
    got.tmp_path.unlink()
    for path in ("/big.pdf", "/err.pdf"):
        with pytest.raises(FetchError):
            f.download_to(BASE + path, tmp_path)
    assert list(tmp_path.iterdir()) == []  # 실패한 임시 파일은 남지 않음


def test_retry_restarts_download_from_scratch(tmp_path):
    import hashlib

    data = b"complete-file"
    f, _, _ = make({"/f.pdf": [httpx.Response(502), httpx.Response(200, content=data)]},
                   limits=FetchLimits(backoff=(0, 0, 0)))
    f.load_robots()
    got = f.download_to(BASE + "/f.pdf", tmp_path)
    assert got.tmp_path.read_bytes() == data and got.sha256 == hashlib.sha256(data).hexdigest()


def test_invalid_base_rejected():
    with pytest.raises(ValueError):
        SafeFetcher("file:///etc/passwd")


def test_interrupted_download_retried_without_leftover_bytes(tmp_path):
    import hashlib

    def broken():
        yield b"partial-garbage"
        raise httpx.ReadError("connection reset")

    data = b"complete-file"
    f, _, _ = make({"/f.pdf": [httpx.Response(200, content=broken()), httpx.Response(200, content=data)]},
                   limits=FetchLimits(backoff=(0, 0, 0)))
    f.load_robots()
    got = f.download_to(BASE + "/f.pdf", tmp_path)
    assert got.attempts == 2 and got.tmp_path.read_bytes() == data
    assert got.sha256 == hashlib.sha256(data).hexdigest()


def test_parse_crawl_delay_supports_fractions_and_groups():
    from backend.collector.http import USER_AGENT, parse_crawl_delay

    assert parse_crawl_delay(["User-agent: *", "Crawl-delay: 0.5"], USER_AGENT) == 0.5
    assert parse_crawl_delay(["User-agent: other", "Crawl-delay: 9", "", "User-agent: *", "Crawl-delay: 1"],
                             USER_AGENT) == 1.0
    assert parse_crawl_delay(["User-agent: *", "Crawl-delay: 1", "User-agent: contest-agent-collector",
                              "Crawl-delay: 3"], USER_AGENT) == 3.0
    assert parse_crawl_delay(["User-agent: *", "Crawl-delay: abc", "Crawl-delay: -2"], USER_AGENT) == 0.0
    assert parse_crawl_delay([], USER_AGENT) == 0.0
