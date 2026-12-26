"""DB 저장·조회 헬퍼(수집기·서비스가 공통으로 사용할 최소 기능).

- upsert_notice / upsert_attachment: (source, source_id), (notice_id, filename) 기준으로 중복 없이 저장하고
  내용 해시가 바뀐 경우에만 갱신한다.
- current_analysis_input / meta_staleness: notice_meta가 현재 공지·첨부 상태와 맞는지 판단한다.
- listed_notices: ENABLED_SOURCES로 출처를 제한해 조회한다(가상/실제 데이터 혼합 방지).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from backend.db import hashing
from backend.db.models import Attachment, Notice, NoticeMeta

KST = timezone(timedelta(hours=9), name="Asia/Seoul")  # Asia/Seoul은 일광절약시간이 없음
END_OF_DAY = time(23, 59, 59)


def deadline_at(end_date: date | None, end_time: time | None) -> datetime | None:
    """계산용 마감 시점. 시각이 명시되지 않으면 마감일 23:59:59(Asia/Seoul)."""
    if end_date is None:
        return None
    return datetime.combine(end_date, end_time or END_OF_DAY, tzinfo=KST)


@dataclass
class UpsertResult:
    id: int
    outcome: str  # created | changed | unchanged


def upsert_notice(s: Session, *, source: str, source_id: str, url: str, title: str, body_html: str,
                  body_text: str, site_category: str | None = None, department: str | None = None,
                  posted_at: date | None = None, now: datetime | None = None) -> UpsertResult:
    """body_html·body_text는 개인정보 제거 후 값을 넘겨야 한다."""
    now = now or datetime.now(KST)
    content_hash = hashing.notice_content_hash(title, body_html)
    values = dict(source=source, source_id=source_id, url=url, title=title, body_html=body_html,
                  body_text=body_text, site_category=site_category, department=department, posted_at=posted_at,
                  content_hash=content_hash, first_seen_at=now, last_seen_at=now, last_changed_at=now)
    new_id = s.execute(insert(Notice).values(**values)
                       .on_conflict_do_nothing(index_elements=["source", "source_id"])
                       .returning(Notice.id)).scalar_one_or_none()
    if new_id is not None:
        return UpsertResult(new_id, "created")

    n = s.execute(select(Notice).where(Notice.source == source, Notice.source_id == source_id)
                  .with_for_update()).scalar_one()
    n.last_seen_at = max(n.last_seen_at, now)
    if n.content_hash == content_hash:
        s.flush()
        return UpsertResult(n.id, "unchanged")
    for k in ("url", "title", "body_html", "body_text", "site_category", "department", "posted_at",
              "content_hash"):
        setattr(n, k, values[k])
    n.last_changed_at = now
    s.flush()
    return UpsertResult(n.id, "changed")


def upsert_attachment(s: Session, *, notice_id: int, filename: str, file_type: str, source_url: str,
                      download_status: str, sha256: str | None = None, size_bytes: int | None = None,
                      storage_path: str | None = None) -> UpsertResult:
    """sha256·다운로드 상태가 바뀌면 파싱 결과를 초기화한다(같은 이름·URL이어도 내용 변경 감지)."""
    a = s.execute(select(Attachment).where(Attachment.notice_id == notice_id, Attachment.filename == filename)
                  ).scalar_one_or_none()
    if a is None:
        a = Attachment(notice_id=notice_id, filename=filename, file_type=file_type, source_url=source_url,
                       download_status=download_status, sha256=sha256, size_bytes=size_bytes,
                       storage_path=storage_path)
        s.add(a)
        s.flush()
        return UpsertResult(a.id, "created")
    changed = (a.sha256, a.download_status, a.source_url, a.file_type) != (sha256, download_status, source_url,
                                                                           file_type)
    a.file_type, a.source_url, a.download_status = file_type, source_url, download_status
    a.sha256, a.size_bytes, a.storage_path = sha256, size_bytes, storage_path
    if changed:
        a.parse_status, a.parse_error, a.extracted_text, a.parsed_at = "pending", None, None, None
        a.parser_version = None
    s.flush()
    return UpsertResult(a.id, "changed" if changed else "unchanged")


def current_analysis_input(s: Session, notice_id: int) -> dict[str, Any]:
    n = s.get(Notice, notice_id)
    if n is None:
        raise LookupError(notice_id)
    atts = s.execute(select(Attachment).where(Attachment.notice_id == notice_id)).scalars()
    return hashing.analysis_input(n.content_hash, [
        {"filename": a.filename, "source_url": a.source_url, "download_status": a.download_status,
         "sha256": a.sha256, "parse_status": a.parse_status, "text_sha256": hashing.text_hash(a.extracted_text)}
        for a in atts])


def meta_staleness(s: Session, notice_id: int) -> list[str]:
    """빈 목록이면 notice_meta가 최신. ['no_meta']이면 분석 결과 없음."""
    m = s.get(NoticeMeta, notice_id)
    if m is None:
        return ["no_meta"]
    current = current_analysis_input(s, notice_id)
    if hashing.analysis_input_hash(current) == m.analysis_input_hash:
        return []
    return hashing.diff_analysis_input(m.analysis_input, current) or ["hash_mismatch"]


def listed_notices(s: Session, enabled_sources: list[str]) -> list[Notice]:
    """ENABLED_SOURCES에 포함된 출처의 공지만 반환한다(최신 게시일 순)."""
    if not enabled_sources:
        raise ValueError("enabled_sources가 비어 있음")
    stmt = (select(Notice).where(Notice.source.in_(enabled_sources))
            .order_by(Notice.posted_at.desc().nulls_last(), Notice.id.desc()))
    return list(s.execute(stmt).scalars())


def delete_missing_attachments(s: Session, notice_id: int, keep_filenames: set[str]) -> list[str]:
    """현재 상세 페이지에 없는 첨부 행을 지운다. 첨부 목록을 정상적으로 수집한 경우에만 호출해야 한다.
    저장소의 파일은 지우지 않는다. 지운 파일명 목록을 돌려준다."""
    rows = s.execute(select(Attachment).where(Attachment.notice_id == notice_id)).scalars().all()
    removed = [a.filename for a in rows if a.filename not in keep_filenames]
    for a in rows:
        if a.filename in removed:
            s.delete(a)
    s.flush()
    return sorted(removed)
