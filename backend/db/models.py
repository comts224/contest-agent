"""DB 테이블 정의 (SQLAlchemy 2.x).

원칙
- 개인정보(이메일·전화번호 등)는 HTML과 텍스트 모두에서 제거한 뒤 저장한다.
  (제거 로직은 수집기 단계에서 구현한다. 이 테이블에는 제거된 값만 들어온다.)
- 모집 상태(예정/진행/마감)는 저장하지 않고 apply_end_at 등으로 조회 시 계산한다.
- 시각은 timestamptz로 저장하며, 서비스 기준 시간대는 Asia/Seoul이다.
- 평가용 정답 데이터(eval/truth)는 어떤 테이블에도 저장하지 않는다.
- 스키마 변경은 반드시 Alembic 마이그레이션으로 한다(backend/db/migrations).
"""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Any

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Index, Integer,
                        MetaData, String, Text, Time, UniqueConstraint, func, text)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

NAMING = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

CATEGORIES = ("공모전", "장학", "비교과", "취업", "교육", "기타")
FILE_TYPES = ("pdf", "hwpx", "hwp", "other")
DOWNLOAD_STATUSES = ("pending", "ok", "failed")
PARSE_STATUSES = ("pending", "ok", "partial", "failed", "unsupported")
APPLY_TYPES = ("period", "rolling", "unknown")
INFO_SOURCES = ("body", "attachment", "unknown")
EXTRACTION_STATUSES = ("ok", "partial", "failed")
CRAWL_STATUSES = ("running", "succeeded", "partial", "failed")
REFRESH_STATUSES = ("running", "ok", "partial", "failed", "stopped")
REFRESH_TRIGGERS = ("manual", "scheduled", "baseline")
CHANGE_TYPES = ("new", "updated")
SHA256_RE = "^[0-9a-f]{64}$"


def _in(col: str, values: tuple[str, ...]) -> str:
    return f"{col} IN ({', '.join(repr(v) for v in values)})"


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


class Source(Base):
    """데이터 출처. 검색·수집 대상 선택은 ENABLED_SOURCES 환경변수로만 한다(enabled 컬럼 없음)."""

    __tablename__ = "sources"
    __table_args__ = (CheckConstraint("code ~ '^[a-z0-9_]+$'", name="code_format"),)

    code: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    base_url: Mapped[str] = mapped_column(Text, nullable=False)
    is_mock: Mapped[bool] = mapped_column(Boolean, nullable=False)  # '가상 데이터' 표시용
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Notice(Base):
    """수집한 공지(개인정보 제거 후)."""

    __tablename__ = "notices"
    __table_args__ = (
        UniqueConstraint("source", "source_id"),
        CheckConstraint(f"content_hash ~ '{SHA256_RE}'", name="content_hash_format"),
        CheckConstraint("last_seen_at >= first_seen_at", name="seen_order"),
        Index("ix_notices_source_posted_at", "source", text("posted_at DESC")),
        Index("ix_notices_title_trgm", "title", postgresql_using="gin", postgresql_ops={"title": "gin_trgm_ops"}),
        Index("ix_notices_body_text_trgm", "body_text", postgresql_using="gin",
              postgresql_ops={"body_text": "gin_trgm_ops"}),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(Text, ForeignKey("sources.code", ondelete="RESTRICT"), nullable=False)
    source_id: Mapped[str] = mapped_column(Text, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    site_category: Mapped[str | None] = mapped_column(Text)
    department: Mapped[str | None] = mapped_column(Text)
    posted_at: Mapped[date | None] = mapped_column(Date)
    body_html: Mapped[str] = mapped_column(Text, nullable=False)   # 개인정보 제거 후
    body_text: Mapped[str] = mapped_column(Text, nullable=False)   # 개인정보 제거 후
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)  # 비활성화에 쓰지 않음
    last_changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    attachments: Mapped[list[Attachment]] = relationship(back_populates="notice", cascade="all, delete-orphan",
                                                         passive_deletes=True)
    meta: Mapped[NoticeMeta | None] = relationship(back_populates="notice", cascade="all, delete-orphan",
                                                   passive_deletes=True, uselist=False)


class Attachment(Base):
    """첨부파일. 이름·URL이 같아도 sha256으로 내용 변경을 감지한다."""

    __tablename__ = "attachments"
    __table_args__ = (
        UniqueConstraint("notice_id", "filename"),
        CheckConstraint(_in("file_type", FILE_TYPES), name="file_type"),
        CheckConstraint(_in("download_status", DOWNLOAD_STATUSES), name="download_status"),
        CheckConstraint(_in("parse_status", PARSE_STATUSES), name="parse_status"),
        CheckConstraint(f"sha256 IS NULL OR sha256 ~ '{SHA256_RE}'", name="sha256_format"),
        CheckConstraint("download_status <> 'ok' OR sha256 IS NOT NULL", name="ok_requires_sha256"),
        CheckConstraint("size_bytes IS NULL OR size_bytes >= 0", name="size_nonneg"),
        # 파싱 결과 일관성(문서 파서 단계)
        CheckConstraint("parse_status <> 'pending' OR (extracted_text IS NULL AND parse_error IS NULL "
                        "AND parser_version IS NULL AND parsed_at IS NULL)", name="parse_pending_clean"),
        CheckConstraint("parse_status = 'pending' OR (parser_version IS NOT NULL AND parsed_at IS NOT NULL)",
                        name="parse_done_recorded"),
        CheckConstraint("parse_status NOT IN ('ok', 'partial') OR extracted_text IS NOT NULL",
                        name="parse_text_when_extracted"),
        CheckConstraint("parse_status NOT IN ('failed', 'unsupported') OR extracted_text IS NULL",
                        name="parse_no_text_when_failed"),
        CheckConstraint("parse_status NOT IN ('partial', 'failed', 'unsupported') OR parse_error IS NOT NULL",
                        name="parse_reason_required"),
        CheckConstraint("parse_status <> 'ok' OR parse_error IS NULL", name="parse_ok_no_reason"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    notice_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("notices.id", ondelete="CASCADE"), nullable=False)
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    file_type: Mapped[str] = mapped_column(Text, nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    storage_path: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    sha256: Mapped[str | None] = mapped_column(String(64))
    download_status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    parse_status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    parse_error: Mapped[str | None] = mapped_column(Text)  # 실패·불완전·미지원 사유
    extracted_text: Mapped[str | None] = mapped_column(Text)  # 개인정보 제거 후. partial이면 불완전한 정보
    parsed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    parser_version: Mapped[str | None] = mapped_column(Text)  # 예: pdf:pypdf-7.4.2/r1, hwpx:r1

    notice: Mapped[Notice] = relationship(back_populates="attachments")


class NoticeMeta(Base):
    """규칙·AI로 추출한 구조화 정보(공지당 최대 1행).

    analysis_input / analysis_input_hash: 분석 당시의 입력 스냅샷과 그 해시.
    현재 공지·첨부 상태로 계산한 값과 다르면 '오래된 분석'이다(backend.db.hashing 참고).
    """

    __tablename__ = "notice_meta"
    __table_args__ = (
        CheckConstraint(_in("category", CATEGORIES), name="category"),
        CheckConstraint(_in("apply_type", APPLY_TYPES), name="apply_type"),
        CheckConstraint(_in("eligibility_source", INFO_SOURCES), name="eligibility_source"),
        CheckConstraint(_in("documents_source", INFO_SOURCES), name="documents_source"),
        CheckConstraint(_in("extraction_status", EXTRACTION_STATUSES), name="extraction_status"),
        CheckConstraint("apply_start_date IS NULL OR apply_end_date IS NULL OR apply_start_date <= apply_end_date",
                        name="apply_date_order"),
        CheckConstraint("apply_end_time_specified = (apply_end_time IS NOT NULL)", name="end_time_specified"),
        CheckConstraint("apply_end_time IS NULL OR apply_end_date IS NOT NULL", name="end_time_needs_date"),
        CheckConstraint("apply_start_time IS NULL OR apply_start_date IS NOT NULL", name="start_time_needs_date"),
        CheckConstraint("(apply_end_date IS NULL) = (apply_end_at IS NULL)", name="end_at_matches_date"),
        CheckConstraint(f"analysis_input_hash ~ '{SHA256_RE}'", name="analysis_input_hash_format"),
        CheckConstraint("extractor <> 'gemini' OR (model IS NOT NULL AND prompt_version IS NOT NULL)",
                        name="llm_version_recorded"),
        CheckConstraint("extraction_status <> 'failed' OR (apply_type = 'unknown' AND apply_end_date IS NULL "
                        "AND required_documents = '[]'::jsonb)", name="failed_has_no_values"),
    )

    notice_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("notices.id", ondelete="CASCADE"),
                                           primary_key=True)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    apply_type: Mapped[str] = mapped_column(Text, nullable=False)
    apply_start_date: Mapped[date | None] = mapped_column(Date)
    apply_start_time: Mapped[time | None] = mapped_column(Time)
    apply_end_date: Mapped[date | None] = mapped_column(Date)
    apply_end_time: Mapped[time | None] = mapped_column(Time)  # 원문에 적힌 시각(없으면 NULL)
    apply_end_time_specified: Mapped[bool] = mapped_column(Boolean, nullable=False)  # '시각 미명시' 표시용
    # 계산용 마감 시점. 시각이 없으면 마감일 23:59:59(Asia/Seoul)로 저장한다.
    apply_end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    eligibility: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    eligibility_source: Mapped[str] = mapped_column(Text, nullable=False, server_default="unknown")
    required_documents: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    documents_source: Mapped[str] = mapped_column(Text, nullable=False, server_default="unknown")
    capacity: Mapped[str | None] = mapped_column(Text)
    evidence: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    extraction_status: Mapped[str] = mapped_column(Text, nullable=False)
    extractor: Mapped[str] = mapped_column(Text, nullable=False)
    extracted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False,
                                                   server_default=func.now())
    analysis_input: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    analysis_input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # 0003: Gemini 구조화 추출
    summary: Mapped[str | None] = mapped_column(Text)         # AI 요약(원문에 없는 숫자가 있으면 저장하지 않음)
    apply_method: Mapped[str | None] = mapped_column(Text)
    conflicts: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    # 필드별 상태: {apply_period|eligibility|required_documents: {status: confirmed|partial|conflict|unknown,
    #  reason}, unverifiable: [...], issues: [...]}. 실패 시 {error: 사유}
    field_status: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    model: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    usage: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))

    notice: Mapped[Notice] = relationship(back_populates="meta")


class CrawlRun(Base):
    """수집 실행 기록."""

    __tablename__ = "crawl_runs"
    __table_args__ = (
        CheckConstraint(_in("status", CRAWL_STATUSES), name="status"),
        CheckConstraint("finished_at IS NULL OR finished_at >= started_at", name="time_order"),
        CheckConstraint("status = 'running' OR finished_at IS NOT NULL", name="finished_when_done"),
        CheckConstraint("pages_fetched >= 0 AND notices_new >= 0 AND notices_changed >= 0 "
                        "AND notices_unchanged >= 0 AND attachments_downloaded >= 0", name="counts_nonneg"),
        Index("ix_crawl_runs_source_started_at", "source", text("started_at DESC")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(Text, ForeignKey("sources.code", ondelete="RESTRICT"), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="running")
    pages_fetched: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    notices_new: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    notices_changed: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    notices_unchanged: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    attachments_downloaded: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    errors: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))


class RefreshRun(Base):
    """통합 갱신(수집→파싱→추출→변경 감지) 실행 기록."""

    __tablename__ = "refresh_runs"
    __table_args__ = (
        CheckConstraint(_in("status", REFRESH_STATUSES), name="status"),
        CheckConstraint(_in("trigger", REFRESH_TRIGGERS), name="trigger"),
        CheckConstraint("status = 'running' OR finished_at IS NOT NULL", name="finished_when_done"),
        CheckConstraint("finished_at IS NULL OR finished_at >= started_at", name="time_order"),
        CheckConstraint("gemini_calls >= 0", name="gemini_calls_nonneg"),
        CheckConstraint("jsonb_typeof(steps) = 'object'", name="steps_object"),
        Index("ix_refresh_runs_started_at", text("started_at DESC")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="running")
    trigger: Mapped[str] = mapped_column(Text, nullable=False)
    live: Mapped[bool] = mapped_column(Boolean, nullable=False)  # Gemini 호출 허용 여부
    steps: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    gemini_calls: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)  # 정제한 요약만(입력값·비밀 값 없음)


class NoticeSnapshot(Base):
    """공지별 중요 항목의 직전 값(변경 비교 기준, 공지당 1행).

    snapshot: {"version", "fields": {항목: {"value", "verified", "pending"?}}, ...}. 확인된 값은 불완전한 분석으로
    덮어쓰지 않는다. revision은 snapshot이 바뀔 때마다 1씩 오른다(같은 변경의 중복 기록 방지와 재발생 구분에 사용).
    """

    __tablename__ = "notice_snapshots"
    __table_args__ = (
        CheckConstraint(f"snapshot_hash ~ '{SHA256_RE}'", name="snapshot_hash_format"),
        CheckConstraint("revision >= 1", name="revision_positive"),
        CheckConstraint("jsonb_typeof(snapshot) = 'object'", name="snapshot_object"),
    )

    notice_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("notices.id", ondelete="CASCADE"),
                                           primary_key=True)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    snapshot_version: Mapped[str] = mapped_column(Text, nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    analysis_input_hash: Mapped[str | None] = mapped_column(String(64))
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)   # 처음 만든 시각
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    refresh_run_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("refresh_runs.id", ondelete="SET NULL"))


class NoticeChange(Base):
    """중요 변경 기록(새 소식의 원천). 신규 공지는 change_type='new'로 1번만 기록한다."""

    __tablename__ = "notice_changes"
    __table_args__ = (
        CheckConstraint(_in("change_type", CHANGE_TYPES), name="change_type"),
        CheckConstraint("jsonb_typeof(changes) = 'array'", name="changes_array"),
        CheckConstraint("change_type = 'new' OR jsonb_array_length(changes) > 0", name="updated_has_changes"),
        CheckConstraint(f"fingerprint ~ '{SHA256_RE}'", name="fingerprint_format"),
        UniqueConstraint("notice_id", "fingerprint"),
        Index("ix_notice_changes_detected_at", "detected_at"),
        Index("ix_notice_changes_notice_id_id", "notice_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    notice_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("notices.id", ondelete="CASCADE"), nullable=False)
    refresh_run_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("refresh_runs.id", ondelete="SET NULL"))
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    change_type: Mapped[str] = mapped_column(Text, nullable=False)
    changes: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False)  # 모든 변경 값이 최신·확정 분석에서 나왔는지
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    revision_before: Mapped[int | None] = mapped_column(Integer)
