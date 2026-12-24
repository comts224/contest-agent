"""수집기 공통 데이터 구조와 인터페이스.

출처(가상 서버, 추후 실제 전북대 홈페이지)가 바뀌어도 pipeline·DB 코드는 그대로 두고
NoticeSource 구현만 추가·교체한다.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from pathlib import PurePosixPath

FILE_TYPES = ("pdf", "hwpx", "hwp", "other")


class CollectorError(Exception):
    """수집 중 오류. kind는 기록·집계용 분류(blocked_url, robots_disallowed, http_status, timeout,
    connection, too_large, redirect, parse, max_pages, ...)."""

    def __init__(self, kind: str, message: str, *, url: str | None = None, attempts: int | None = None):
        super().__init__(message)
        self.kind, self.message, self.url, self.attempts = kind, message, url, attempts


class FetchError(CollectorError):
    status: int | None = None        # HTTP 상태 코드(http_status일 때)
    retry_after: float | None = None


class ParseError(CollectorError):
    def __init__(self, message: str, *, url: str | None = None):
        super().__init__("parse", message, url=url)


@dataclass(frozen=True)
class ListingItem:
    source_id: str
    fetch_url: str  # 수집기가 요청할 내부 주소


@dataclass(frozen=True)
class RawAttachment:
    filename: str
    file_type: str
    public_url: str  # DB에 저장하고 사용자에게 보여줄 원본 링크
    fetch_url: str   # 다운로드에 쓰는 내부 주소


@dataclass
class RawNotice:
    """출처에서 받은 그대로의 공지(개인정보 제거 전). pipeline이 정제한 뒤 저장한다."""

    source: str
    source_id: str
    public_url: str
    title: str
    body_html: str
    site_category: str | None = None
    department: str | None = None
    posted_at: date | None = None
    attachments: list[RawAttachment] = field(default_factory=list)
    # 첨부 목록을 정상적으로 끝까지 읽었는지. False이면 사라진 첨부를 삭제하지 않는다.
    attachments_complete: bool = True
    warnings: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class DownloadResult:
    status: str  # ok | failed  (다운로드 결과일 뿐, 문서가 정상인지/파싱 가능한지와는 무관)
    sha256: str | None = None
    size_bytes: int | None = None
    storage_path: str | None = None
    error: CollectorError | None = None


def file_type_of(filename: str, declared: str | None = None) -> str:
    if declared in FILE_TYPES:
        return declared
    ext = PurePosixPath(filename).suffix.lower().lstrip(".")
    return ext if ext in FILE_TYPES else "other"


class NoticeSource(ABC):
    """출처별 수집기. 모든 HTTP 요청은 SafeFetcher를 거쳐야 한다."""

    code: str

    @abstractmethod
    def prepare(self) -> None:
        """수집 시작 전 준비(robots.txt 확인 등). 실패하면 CollectorError."""

    @abstractmethod
    def iter_listing(self) -> Iterator[ListingItem]:
        """목록 페이지를 넘기며 공지를 순서대로 돌려준다. 중간 페이지 실패 시 CollectorError."""

    @abstractmethod
    def fetch_detail(self, item: ListingItem) -> RawNotice:
        """상세 페이지를 받아 RawNotice로 변환한다."""

    @abstractmethod
    def download(self, attachment: RawAttachment, store) -> DownloadResult:
        """첨부를 내려받아 저장소에 보관한다. 실패는 예외 대신 DownloadResult(status='failed')."""

    @property
    def pages_fetched(self) -> int:
        return 0
