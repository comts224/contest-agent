"""SafeFetcher: 수집기의 모든 HTTP 요청이 거치는 단일 통로.

- 허용 주소: 생성 시 지정한 수집 주소와 scheme·host·port가 같은 URL만 요청한다. 그 밖은 요청 없이 거부.
- 리다이렉트: 자동으로 따라가지 않고 한 단계씩 허용 주소인지 확인한다(최대 max_redirects).
- robots.txt: load_robots()를 먼저 호출해야 다른 요청이 가능하다. 금지 경로는 요청하지 않으며
  Crawl-delay를 지킨다. robots.txt를 무시하는 옵션은 두지 않는다.
- 요청 간격: max(min_interval, robots Crawl-delay). 재시도 요청에도 적용한다.
- 재시도: max_retries는 '첫 요청이 실패한 뒤 다시 보내는 횟수'다.
  총 시도 횟수 = 1 + max_retries (기본 3 → 최대 4회). 대기 1→2→4초.
  재시도 대상: 타임아웃, 연결 오류, HTTP 5xx, 429(Retry-After 존중, 상한 있음). 그 밖의 4xx는 재시도하지 않는다.
- 크기 제한: Content-Length와 실제 수신량을 모두 확인하고, 넘으면 즉시 중단한다.
- 첨부 다운로드는 임시 파일(.part)로 받으며, 실패하면 임시 파일을 지운다.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import time
import urllib.robotparser
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

from backend.collector.base import FetchError

USER_AGENT = "contest-agent-collector/0.1 (mock-only)"
MB = 1024 * 1024


@dataclass(frozen=True)
class FetchLimits:
    connect_timeout: float = 5.0
    read_timeout: float = 15.0
    max_retries: int = 3                      # 재시도 횟수(총 시도 = 1 + max_retries)
    backoff: tuple[float, ...] = (1.0, 2.0, 4.0)  # n번째 재시도 전 대기(초)
    max_retry_after: float = 30.0             # 429/503 Retry-After 상한(초)
    max_html_bytes: int = 2 * MB
    max_attachment_bytes: int = 20 * MB
    max_redirects: int = 5

    @property
    def max_attempts(self) -> int:
        return 1 + self.max_retries


@dataclass(frozen=True)
class FetchedText:
    url: str       # 리다이렉트를 거친 최종 주소
    text: str
    attempts: int


@dataclass(frozen=True)
class Downloaded:
    tmp_path: Path
    sha256: str
    size_bytes: int
    attempts: int


class _Retryable(Exception):
    def __init__(self, err: FetchError, retry_after: float | None = None):
        self.err, self.retry_after = err, retry_after


def _origin(url: str) -> tuple[str, str, int]:
    p = urlsplit(url)
    scheme = p.scheme.lower()
    port = p.port or {"http": 80, "https": 443}.get(scheme, -1)
    return scheme, (p.hostname or "").lower(), port


class _MemorySink:
    def __init__(self):
        self.buf = bytearray()

    def reset(self):
        self.buf.clear()

    def write(self, chunk: bytes):
        self.buf.extend(chunk)


class _FileSink:
    def __init__(self, fh):
        self.fh, self.h = fh, hashlib.sha256()

    def reset(self):
        self.fh.seek(0)
        self.fh.truncate()
        self.h = hashlib.sha256()

    def write(self, chunk: bytes):
        self.fh.write(chunk)
        self.h.update(chunk)


class SafeFetcher:
    def __init__(self, fetch_base: str, *, limits: FetchLimits = FetchLimits(), min_interval: float = 1.0,
                 user_agent: str = USER_AGENT, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic):
        origin = _origin(fetch_base)
        if origin[0] not in ("http", "https") or not origin[1]:
            raise ValueError(f"수집 주소는 http(s) URL이어야 합니다: {fetch_base!r}")
        if min_interval < 0:
            raise ValueError("min_interval은 0 이상이어야 합니다.")
        self.base = fetch_base.rstrip("/") + "/"
        self.origin = origin
        self.limits = limits
        self.min_interval = min_interval
        self.user_agent = user_agent
        self._sleep, self._clock = sleep, clock
        self._last_request: float | None = None
        self._robots: urllib.robotparser.RobotFileParser | None = None
        self.crawl_delay: float = 0.0
        self.requests_sent = 0
        self.client = httpx.Client(
            transport=transport, follow_redirects=False, headers={"User-Agent": user_agent},
            timeout=httpx.Timeout(limits.read_timeout, connect=limits.connect_timeout))

    # ---- 정책 ---------------------------------------------------------------------------------
    @property
    def delay(self) -> float:
        return max(self.min_interval, self.crawl_delay)

    def is_allowed(self, url: str) -> bool:
        return _origin(url) == self.origin

    def _check(self, url: str, *, robots: bool = True) -> None:
        if not self.is_allowed(url):
            raise FetchError("blocked_url", "허용된 수집 주소 밖의 URL이라 요청하지 않음", url=url, attempts=0)
        if robots:
            if self._robots is None:
                raise RuntimeError("load_robots()를 먼저 호출해야 합니다.")
            if not self._robots.can_fetch(self.user_agent, url):
                raise FetchError("robots_disallowed", "robots.txt가 금지한 경로라 요청하지 않음", url=url,
                                 attempts=0)

    def load_robots(self) -> None:
        """robots.txt를 읽는다. 404 등 4xx면 제한 없음, 5xx·연결 실패면 수집을 시작하지 않는다(RFC 9309)."""
        url = urljoin(self.base, "/robots.txt")
        rp = urllib.robotparser.RobotFileParser(url)
        try:
            fetched = self._fetch(url, self.limits.max_html_bytes, _MemorySink(), robots=False)
            lines = fetched[0].buf.decode("utf-8", errors="replace").splitlines()
            rp.parse(lines)
        except FetchError as e:
            status = getattr(e, "status", None)
            if e.kind == "http_status" and status is not None and 400 <= status < 500:
                lines = []
                rp.parse(lines)  # robots.txt 없음 → 제한 없음
            else:
                raise FetchError("robots_unavailable", f"robots.txt를 확인할 수 없어 수집하지 않음: {e.message}",
                                 url=url, attempts=e.attempts) from e
        # urllib.robotparser는 정수 Crawl-delay만 읽으므로(0.5 등 무시) 직접 해석한다.
        self.crawl_delay = parse_crawl_delay(lines, self.user_agent)
        self._robots = rp

    # ---- 요청 ---------------------------------------------------------------------------------
    def get_text(self, url: str) -> FetchedText:
        sink, final_url, attempts, encoding = self._fetch(url, self.limits.max_html_bytes, _MemorySink())
        return FetchedText(final_url, bytes(sink.buf).decode(encoding or "utf-8", errors="replace"), attempts)

    def download_to(self, url: str, tmp_dir: Path) -> Downloaded:
        """임시 파일로 내려받고 SHA-256을 계산한다. 실패하면 임시 파일을 지우고 FetchError."""
        tmp_dir.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(suffix=".part", dir=tmp_dir)
        path = Path(name)
        try:
            with os.fdopen(fd, "wb") as fh:
                sink = _FileSink(fh)
                _, _, attempts, _ = self._fetch(url, self.limits.max_attachment_bytes, sink)
                size = fh.tell()
            return Downloaded(path, sink.h.hexdigest(), size, attempts)
        except BaseException:
            path.unlink(missing_ok=True)
            raise

    def close(self) -> None:
        self.client.close()

    def _wait_turn(self) -> None:
        if self._last_request is not None:
            remaining = self.delay - (self._clock() - self._last_request)
            if remaining > 0:
                self._sleep(remaining)
        self._last_request = self._clock()

    def _fetch(self, url: str, max_bytes: int, sink, *, robots: bool = True):
        """재시도를 포함한 요청. 반환: (sink, 최종 URL, 시도 횟수, 인코딩)."""
        self._check(url, robots=robots)
        last: FetchError | None = None
        for attempt in range(1, self.limits.max_attempts + 1):
            if attempt > 1:
                wait = self.limits.backoff[min(attempt - 2, len(self.limits.backoff) - 1)]
                if last is not None and getattr(last, "retry_after", None):
                    wait = max(wait, last.retry_after)
                self._sleep(min(wait, self.limits.max_retry_after))
            sink.reset()
            try:
                final_url, encoding = self._attempt(url, max_bytes, sink, robots=robots)
                return sink, final_url, attempt, encoding
            except _Retryable as r:
                last = r.err
                last.retry_after = r.retry_after
            except FetchError as e:
                e.attempts = attempt
                raise
        assert last is not None
        last.attempts = self.limits.max_attempts
        last.message = f"{last.message} (총 {self.limits.max_attempts}회 시도 후 실패)"
        raise last

    def _attempt(self, url: str, max_bytes: int, sink, *, robots: bool) -> tuple[str, str | None]:
        current = url
        for _hop in range(self.limits.max_redirects + 1):
            self._check(current, robots=robots)
            self._wait_turn()
            self.requests_sent += 1
            try:
                with self.client.stream("GET", current) as r:
                    if r.is_redirect:
                        loc = r.headers.get("location")
                        if not loc:
                            raise FetchError("redirect", "Location 없는 리다이렉트", url=current)
                        current = urljoin(current, loc)
                        continue
                    if r.status_code == 429 or r.status_code >= 500:
                        err = FetchError("http_status", f"HTTP {r.status_code}", url=current)
                        err.status = r.status_code
                        raise _Retryable(err, _retry_after(r.headers.get("retry-after")))
                    if r.status_code >= 400:
                        err = FetchError("http_status", f"HTTP {r.status_code}", url=current)
                        err.status = r.status_code
                        raise err
                    declared = r.headers.get("content-length")
                    if declared and declared.isdigit() and int(declared) > max_bytes:
                        raise FetchError("too_large", f"크기 제한 초과({int(declared)} > {max_bytes} bytes)",
                                         url=current)
                    total = 0
                    for chunk in r.iter_bytes():
                        total += len(chunk)
                        if total > max_bytes:
                            raise FetchError("too_large", f"크기 제한 초과(>{max_bytes} bytes, 수신 중단)",
                                             url=current)
                        sink.write(chunk)
                    return current, r.charset_encoding
            except httpx.TimeoutException as e:
                raise _Retryable(FetchError("timeout", f"타임아웃({type(e).__name__})", url=current)) from e
            except httpx.TransportError as e:
                raise _Retryable(FetchError("connection", f"연결 오류({type(e).__name__})", url=current)) from e
        raise FetchError("redirect", f"리다이렉트가 {self.limits.max_redirects}회를 넘음", url=url)


def parse_crawl_delay(lines: list[str], user_agent: str) -> float:
    """우리 User-Agent 그룹의 Crawl-delay(소수 허용), 없으면 '*' 그룹 값, 둘 다 없으면 0."""
    token = user_agent.split("/")[0].lower()
    found: dict[str, float] = {}
    agents: list[str] = []
    in_rules = False
    for raw in lines:
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (x.strip() for x in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if in_rules:
                agents, in_rules = [], False
            agents.append(value.lower())
            continue
        in_rules = True
        if key == "crawl-delay":
            try:
                delay = float(value)
            except ValueError:
                continue
            if delay < 0 or delay != delay:
                continue
            for a in agents:
                group = "self" if a != "*" and a in token else a
                found.setdefault(group, delay)
    return found.get("self", found.get("*", 0.0))


def _retry_after(value: str | None) -> float | None:
    if value and value.strip().isdigit():
        return float(value.strip())
    return None
