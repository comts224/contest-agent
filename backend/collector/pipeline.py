"""수집 실행: 목록 → 상세 → 정제 → 첨부 다운로드 → DB 저장, 그리고 crawl_runs 기록.

- ENABLED_SOURCES에 없는 출처는 실행하지 않는다(crawl_runs 행도 만들지 않음).
- 네트워크 작업(상세·첨부)을 먼저 끝낸 뒤 공지 1건 단위 트랜잭션으로 저장·커밋한다.
  한 공지가 실패해도 이미 저장한 공지는 남고, 실패한 공지는 DB를 건드리지 않는다.
- 저장 전에 HTML(실행 요소·이벤트 속성 제거 + 개인정보 제거)과 본문 텍스트(개인정보 제거)를 정제한다.
- 목록에서 사라진 공지는 삭제하지 않는다(last_seen_at만 갱신되지 않음).
- 사라진 첨부 행은 상세 페이지와 첨부 목록을 정상적으로 읽은 경우에만 지운다.
  요청 실패·파싱 오류는 첨부 삭제로 판단하지 않는다.
- 첨부 다운로드 성공(download_status='ok')은 문서가 정상이라는 뜻이 아니다. parse_status는 'pending'으로
  두고 문서 파서 단계에서 판정한다(손상 PDF도 다운로드는 성공할 수 있음).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.collector.base import CollectorError, ListingItem, NoticeSource, RawNotice
from backend.collector.sanitize import clean_html, html_to_text, scrub_text
from backend.collector.storage import AttachmentStore
from backend.db import repository
from backend.db.models import CrawlRun, Source

MAX_ERRORS = 200


class SourceNotEnabled(RuntimeError):
    pass


@dataclass
class RunReport:
    run_id: int | None
    source: str
    status: str = "running"
    pages_fetched: int = 0
    listed: int = 0
    notices_new: int = 0
    notices_changed: int = 0
    notices_unchanged: int = 0
    notices_failed: int = 0
    attachments_downloaded: int = 0
    attachments_failed: int = 0
    attachments_deleted: int = 0
    errors: list[dict] = field(default_factory=list)

    def add_error(self, stage: str, err: CollectorError | Exception | dict, **ctx) -> None:
        if len(self.errors) >= MAX_ERRORS:
            return
        if isinstance(err, CollectorError):
            entry = {"kind": err.kind, "message": err.message}
            if err.attempts is not None:
                entry["attempts"] = err.attempts
        elif isinstance(err, dict):
            entry = dict(err)
        else:
            entry = {"kind": type(err).__name__, "message": str(err)[:300]}
        entry = {"stage": stage, **ctx, **entry}
        self.errors.append({k: (scrub_text(v)[:300] if isinstance(v, str) else v) for k, v in entry.items()})


def _sanitized(raw: RawNotice) -> dict:
    body_html = clean_html(raw.body_html)
    return dict(source=raw.source, source_id=raw.source_id, url=raw.public_url, title=scrub_text(raw.title),
                body_html=body_html, body_text=html_to_text(body_html),
                site_category=scrub_text(raw.site_category) if raw.site_category else None,
                department=scrub_text(raw.department) if raw.department else None, posted_at=raw.posted_at)


def run_collection(session_factory: Callable[[], Session], source: NoticeSource, store: AttachmentStore, *,
                   enabled_sources: list[str], now: Callable[[], datetime] | None = None) -> RunReport:
    if source.code not in enabled_sources:
        raise SourceNotEnabled(f"ENABLED_SOURCES에 없는 출처라 수집하지 않음: {source.code}")
    now = now or (lambda: datetime.now(repository.KST))

    with session_factory() as s:
        if s.get(Source, source.code) is None:
            raise SourceNotEnabled(f"sources 테이블에 없는 출처: {source.code}")
        run = CrawlRun(source=source.code, status="running")
        s.add(run)
        s.commit()
        report = RunReport(run.id, source.code)

    try:
        _collect(session_factory, source, store, report, now)
    except Exception as e:  # 예상하지 못한 오류도 실행 기록은 남긴다
        report.add_error("unexpected", e)
        report.status = "failed"
    finally:
        report.pages_fetched = source.pages_fetched
        if report.status == "running":
            processed = report.notices_new + report.notices_changed + report.notices_unchanged
            if report.listed and processed == 0:
                report.status = "failed"
            else:
                report.status = "partial" if report.errors else "succeeded"
        _finish_run(session_factory, report)
    return report


def _collect(session_factory, source: NoticeSource, store: AttachmentStore, report: RunReport, now) -> None:
    store.cleanup_tmp()
    try:
        source.prepare()
    except CollectorError as e:
        report.add_error("robots", e)
        report.status = "failed"
        return

    items: list[ListingItem] = []
    seen: set[str] = set()
    try:
        for item in source.iter_listing():
            if item.source_id not in seen:
                seen.add(item.source_id)
                items.append(item)
    except CollectorError as e:
        report.add_error("listing", e, url=e.url)
        if not items:
            report.status = "failed"
            return
    report.listed = len(items)

    for item in items:
        _collect_one(session_factory, source, store, report, item, now)


def _collect_one(session_factory, source, store, report: RunReport, item: ListingItem, now) -> None:
    try:
        raw = source.fetch_detail(item)
    except CollectorError as e:
        report.notices_failed += 1
        report.add_error("detail", e, source_id=item.source_id)
        return
    for w in raw.warnings:
        report.add_error("detail", w, source_id=item.source_id)

    values = _sanitized(raw)
    downloads = []
    for att in raw.attachments:
        result = source.download(att, store)
        downloads.append((att, result))
        if result.status == "ok":
            report.attachments_downloaded += 1
        else:
            report.attachments_failed += 1
            report.add_error("attachment", result.error, source_id=item.source_id, filename=att.filename)

    try:
        with session_factory() as s:
            res = repository.upsert_notice(s, now=now(), **values)
            for att, result in downloads:
                repository.upsert_attachment(
                    s, notice_id=res.id, filename=att.filename, file_type=att.file_type, source_url=att.public_url,
                    download_status=result.status, sha256=result.sha256, size_bytes=result.size_bytes,
                    storage_path=result.storage_path)
            if raw.attachments_complete:
                removed = repository.delete_missing_attachments(s, res.id, {a.filename for a in raw.attachments})
                report.attachments_deleted += len(removed)
            s.commit()
    except SQLAlchemyError as e:
        report.notices_failed += 1
        report.add_error("db", e, source_id=item.source_id)
        return
    counter = {"created": "notices_new", "changed": "notices_changed", "unchanged": "notices_unchanged"}[res.outcome]
    setattr(report, counter, getattr(report, counter) + 1)


def _finish_run(session_factory, report: RunReport) -> None:
    with session_factory() as s:
        run = s.execute(select(CrawlRun).where(CrawlRun.id == report.run_id)).scalar_one()
        run.status = report.status
        run.finished_at = func.now()
        run.pages_fetched = report.pages_fetched
        run.notices_new = report.notices_new
        run.notices_changed = report.notices_changed
        run.notices_unchanged = report.notices_unchanged
        run.attachments_downloaded = report.attachments_downloaded
        run.errors = report.errors
        s.commit()
