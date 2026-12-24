"""출처 코드 → 수집기 생성.

실제 전북대 홈페이지 수집기(jbnu)는 학교의 데이터 활용 허락 전까지 구현·등록하지 않는다.
허락 후 같은 NoticeSource 인터페이스로 구현해 여기에 등록하면 pipeline·DB·서비스는 수정하지 않는다.
"""

from __future__ import annotations

from backend.collector.base import NoticeSource
from backend.collector.http import SafeFetcher
from backend.config import CollectorSettings


class UnknownSource(ValueError):
    pass


def build_source(code: str, settings: CollectorSettings, **fetcher_kwargs) -> NoticeSource:
    if code == "mock_site":
        from backend.collector.sources.mock_site import MockSiteSource

        fetcher = SafeFetcher(settings.mock_site_fetch_base, min_interval=settings.min_interval, **fetcher_kwargs)
        return MockSiteSource(fetcher, fetch_base=settings.mock_site_fetch_base,
                              public_base=settings.mock_site_public_base)
    raise UnknownSource(f"등록된 수집기가 없는 출처: {code!r}")
