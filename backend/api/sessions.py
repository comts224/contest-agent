"""대화 세션 저장소(서버 메모리 전용).

- 세션 ID는 secrets로 만든 추측 불가능한 값이다. 요청은 X-Session-Id 헤더로만 받는다(URL·쿼리에 넣지 않으므로
  접근 로그에 남지 않는다). 이 모듈은 세션 ID·사용자 조건을 로그에 쓰지 않는다.
- 세션은 자기 ID로만 조회된다. 다른 세션의 ID·조건을 돌려주는 기능은 없다.
- 마지막 사용 후 ttl초가 지나면 만료되어 지워진다. 최대 개수에 도달하면 만료분을 정리하고, 그래도 가득 차면 거부한다
  (다른 사용자의 세션을 임의로 밀어내지 않는다).
- 같은 세션의 질문은 한 번에 하나만 처리한다(진행 중이면 busy).
"""

from __future__ import annotations

import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from backend.agent.controller import AgentSession

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")  # token_urlsafe(32)


class SessionLimitReached(Exception):
    pass


@dataclass
class _Entry:
    session: AgentSession
    last_used: float
    lock: threading.Lock = field(default_factory=threading.Lock)


class SessionStore:
    def __init__(self, ttl: float, max_sessions: int, clock: Callable[[], float] = time.monotonic):
        self.ttl = ttl
        self.max_sessions = max_sessions
        self.clock = clock
        self._items: dict[str, _Entry] = {}
        self._mu = threading.Lock()

    def _purge(self, now: float) -> None:
        for sid in [k for k, e in self._items.items() if now - e.last_used > self.ttl and not e.lock.locked()]:
            del self._items[sid]

    def create(self) -> str:
        with self._mu:
            now = self.clock()
            self._purge(now)
            if len(self._items) >= self.max_sessions:
                raise SessionLimitReached
            sid = secrets.token_urlsafe(32)
            while sid in self._items:
                sid = secrets.token_urlsafe(32)
            self._items[sid] = _Entry(AgentSession(), now)
            return sid

    def _find(self, sid: str | None) -> tuple[str, _Entry] | None:
        """형식이 맞고, 저장된 ID와 정확히 같고, 만료되지 않은 세션만 돌려준다."""
        if not sid or not SESSION_ID_RE.fullmatch(sid):
            return None
        e = self._items.get(sid)
        if e is None:
            return None
        if self.clock() - e.last_used > self.ttl and not e.lock.locked():
            del self._items[sid]
            return None
        return sid, e

    def get(self, sid: str | None) -> _Entry | None:
        with self._mu:
            found = self._find(sid)
            if found is None:
                return None
            found[1].last_used = self.clock()
            return found[1]

    def remove(self, sid: str | None) -> bool:
        with self._mu:
            found = self._find(sid)
            if found is None:
                return False
            del self._items[found[0]]
            return True

    def touch(self, entry: _Entry) -> None:
        with self._mu:
            entry.last_used = self.clock()

    def __len__(self) -> int:
        with self._mu:
            self._purge(self.clock())
            return len(self._items)
