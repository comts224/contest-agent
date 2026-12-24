"""가상 공지 샌드박스 수집기.

- 가상 서버에 HTTP로 요청해 받은 HTML만 파싱한다(가상 서버의 원본 데이터 파일·정답 파일·서버 코드를 읽지 않음).
- 목록: tr[data-notice-id] 행과 a[rel=next] 링크를 따라 끝까지(최대 페이지 수, 반복 감지).
- 상세: article.notice, dl.notice-meta, div.notice-body, section.attachments의 a.attachment.
- 내부 수집 주소(fetch_base)로 요청하고, DB에는 사용자용 원본 링크(public_base)로 바꿔 저장한다.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import date
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup

from backend.collector.base import (CollectorError, DownloadResult, ListingItem, NoticeSource, ParseError,
                                    RawAttachment, RawNotice, file_type_of)
from backend.collector.http import SafeFetcher
from backend.collector.storage import AttachmentStore

LIST_PATH = "/notices"
ID_RE = re.compile(r"^\d{1,12}$")


class MockSiteSource(NoticeSource):
    code = "mock_site"

    def __init__(self, fetcher: SafeFetcher, *, fetch_base: str, public_base: str, max_pages: int = 50):
        self.fetcher = fetcher
        self.fetch_base = fetch_base.rstrip("/")
        self.public_base = public_base.rstrip("/")
        self.max_pages = max_pages
        self._pages = 0

    @property
    def pages_fetched(self) -> int:
        return self._pages

    def to_public(self, fetch_url: str) -> str:
        p = urlsplit(fetch_url)
        return self.public_base + p.path + (f"?{p.query}" if p.query else "")

    def _get(self, url: str):
        page = self.fetcher.get_text(url)
        self._pages += 1
        return page, BeautifulSoup(page.text, "html.parser")

    def prepare(self) -> None:
        self.fetcher.load_robots()

    def iter_listing(self) -> Iterator[ListingItem]:
        url: str | None = self.fetch_base + LIST_PATH
        seen: set[str] = set()
        count = 0
        while url:
            if url in seen:
                raise ParseError("목록 페이지 이동이 반복됨", url=url)
            if count >= self.max_pages:
                raise CollectorError("max_pages", f"최대 페이지 수({self.max_pages}) 초과", url=url)
            seen.add(url)
            page, soup = self._get(url)
            count += 1
            rows = soup.select("table.notice-table tr[data-notice-id]")
            if not rows and soup.select_one("p.empty") is None:
                raise ParseError("목록 구조를 찾을 수 없음", url=page.url)
            for tr in rows:
                sid = str(tr.get("data-notice-id", "")).strip()
                link = tr.select_one("td.title a[href]")
                if not ID_RE.match(sid) or link is None:
                    raise ParseError(f"목록 행 형식 오류(id={sid!r})", url=page.url)
                yield ListingItem(sid, urljoin(page.url, str(link["href"])))
            nxt = soup.select_one('nav.pagination a[rel="next"][href]')
            url = urljoin(page.url, str(nxt["href"])) if nxt else None

    def fetch_detail(self, item: ListingItem) -> RawNotice:
        page, soup = self._get(item.fetch_url)
        art = soup.select_one("article.notice[data-notice-id]")
        if art is None or str(art["data-notice-id"]).strip() != item.source_id:
            raise ParseError("상세 페이지 구조 또는 공지 ID 불일치", url=page.url)
        title_el = art.select_one("h1.notice-title")
        body_el = art.select_one("div.notice-body")
        if title_el is None or body_el is None:
            raise ParseError("제목 또는 본문을 찾을 수 없음", url=page.url)

        def text_of(sel: str) -> str | None:
            el = art.select_one(sel)
            return el.get_text(" ", strip=True) or None if el else None

        posted = None
        t = art.select_one("dd.posted-at time[datetime]")
        if t is not None:
            try:
                posted = date.fromisoformat(str(t["datetime"])[:10])
            except ValueError as e:
                raise ParseError(f"게시일 형식 오류: {t['datetime']!r}", url=page.url) from e

        notice = RawNotice(source=self.code, source_id=item.source_id, public_url=self.to_public(page.url),
                           title=title_el.get_text(" ", strip=True), body_html=body_el.decode_contents().strip(),
                           site_category=text_of("dd.category"), department=text_of("dd.department"),
                           posted_at=posted)
        self._parse_attachments(art, page.url, notice)
        return notice

    def _parse_attachments(self, art, page_url: str, notice: RawNotice) -> None:
        sec = art.select_one("section.attachments")
        links = sec.select("a.attachment[href]") if sec is not None else []
        if sec is None or (not links and sec.select_one("p.empty") is None):
            notice.attachments_complete = False
            notice.warnings.append({"kind": "parse", "message": "첨부 목록 구조를 확인할 수 없어 첨부 삭제 판단을 보류"})
            return
        names: set[str] = set()
        for a in links:
            href = urljoin(page_url, str(a["href"]))
            if not self.fetcher.is_allowed(href):
                notice.attachments_complete = False
                notice.warnings.append({"kind": "blocked_url", "url": href[:300],
                                        "message": "허용된 수집 주소 밖의 첨부 링크라 요청하지 않음"})
                continue
            filename = a.get_text(strip=True) or unquote(urlsplit(href).path.rsplit("/", 1)[-1])
            if not filename or "/" in filename or "\\" in filename or filename in names:
                notice.attachments_complete = False
                notice.warnings.append({"kind": "parse", "message": f"첨부 파일명 오류 또는 중복: {filename!r}"})
                continue
            names.add(filename)
            notice.attachments.append(RawAttachment(filename=filename,
                                                    file_type=file_type_of(filename, a.get("data-type")),
                                                    public_url=self.to_public(href), fetch_url=href))

    def download(self, attachment: RawAttachment, store: AttachmentStore) -> DownloadResult:
        try:
            got = self.fetcher.download_to(attachment.fetch_url, store.tmp_dir)
        except CollectorError as e:
            return DownloadResult("failed", error=e)
        try:
            path = store.finalize(got.tmp_path, got.sha256, attachment.filename)
        except OSError as e:
            got.tmp_path.unlink(missing_ok=True)
            return DownloadResult("failed", error=CollectorError("storage", f"저장 실패({type(e).__name__})",
                                                                url=attachment.fetch_url))
        return DownloadResult("ok", got.sha256, got.size_bytes, path)
