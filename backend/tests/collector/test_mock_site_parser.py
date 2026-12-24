"""가상 공지 수집기 파싱 테스트(실제 HTTP, 테스트용 가상 서버, DB 불필요)."""

from __future__ import annotations

from datetime import date

import httpx
import pytest

from backend.collector.base import CollectorError, ListingItem, ParseError
from backend.collector.http import SafeFetcher
from backend.collector.sources.mock_site import MockSiteSource
from backend.tests.collector.conftest import PUBLIC_BASE, mock_server


def source_for(base, **kw):
    fetcher = SafeFetcher(base, min_interval=0.0, transport=kw.pop("transport", None))
    src = MockSiteSource(fetcher, fetch_base=base, public_base=PUBLIC_BASE, **kw)
    src.prepare()
    return src


@pytest.fixture(scope="module")
def base():
    with mock_server() as b:
        yield b


def test_listing_follows_pagination_to_the_end(base):
    src = source_for(base)
    items = list(src.iter_listing())
    assert len(items) == 30 and len({i.source_id for i in items}) == 30
    assert src.pages_fetched == 3
    assert all(i.fetch_url.startswith(base + "/notices/") for i in items)


def test_robots_crawl_delay_read_from_server(base):
    with mock_server(crawl_delay="0.25") as slow:
        src = source_for(slow)
        assert src.fetcher.crawl_delay == 0.25 and src.fetcher.delay == 0.25
    assert source_for(base).fetcher.crawl_delay == 0.0


def test_detail_fields_and_public_urls(base):
    src = source_for(base)
    n = src.fetch_detail(ListingItem("1001", base + "/notices/1001"))
    assert n.source == "mock_site" and n.source_id == "1001"
    assert n.public_url == f"{PUBLIC_BASE}/notices/1001"
    assert n.title.startswith("[가상]") and n.site_category == "공모전" and n.department
    assert isinstance(n.posted_at, date)
    assert "<p>" in n.body_html and n.attachments_complete and not n.warnings
    assert [(a.filename, a.file_type) for a in n.attachments] == [("공고문.pdf", "pdf"), ("참가신청서.hwpx", "hwpx")]
    for a in n.attachments:
        assert a.public_url.startswith(f"{PUBLIC_BASE}/files/1001/") and a.fetch_url.startswith(base + "/files/1001/")


def test_detail_without_attachments_is_complete(base):
    n = source_for(base).fetch_detail(ListingItem("1003", base + "/notices/1003"))
    assert n.attachments == [] and n.attachments_complete


def test_detail_id_mismatch_is_parse_error(base):
    with pytest.raises(ParseError):
        source_for(base).fetch_detail(ListingItem("1002", base + "/notices/1001"))


def test_missing_detail_is_http_error(base):
    with pytest.raises(CollectorError) as e:
        source_for(base).fetch_detail(ListingItem("9999", base + "/notices/9999"))
    assert e.value.kind == "http_status" and e.value.attempts == 1


def test_max_pages_limit(base):
    with pytest.raises(CollectorError) as e:
        list(source_for(base, max_pages=2).iter_listing())
    assert e.value.kind == "max_pages"


def test_pagination_loop_detected():
    page = ('<table class="notice-table"><tr data-notice-id="1"><td class="title"><a href="/notices/1">t</a></td>'
            '</tr></table><nav class="pagination"><a rel="next" href="/notices">다음</a></nav>')

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(200, text=page)

    src = source_for("http://loop.test", transport=httpx.MockTransport(handler))
    with pytest.raises(ParseError):
        list(src.iter_listing())


def test_unexpected_listing_structure_is_parse_error():
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text="<html><body>점검 중</body></html>")

    src = source_for("http://maint.test", transport=httpx.MockTransport(handler))
    with pytest.raises(ParseError):
        list(src.iter_listing())
