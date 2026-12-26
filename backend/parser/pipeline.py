"""문서 파싱 실행: 대상 선택 → 경로·무결성 확인 → 별도 프로세스에서 파싱 → 개인정보 제거 → 저장.

대상(다운로드가 성공한 첨부만):
- 기본: parse_status='pending' (새 첨부, 그리고 수집기가 내용 변경을 감지해 초기화한 첨부)
- retry_failed / retry_partial: failed·partial도 다시 파싱
- outdated: 파서 버전이 현재와 다른 첨부도 다시 파싱
- all_: 다운로드된 첨부 전체
변경되지 않은 정상 파일은 옵션 없이 다시 파싱하지 않는다.

안전·무결성:
- 저장 경로가 저장소 밖을 가리키면 거부(unsafe_storage_path), 파일이 없으면 file_missing.
- 파일을 한 번 읽어 SHA-256을 DB 값과 비교하고, 다르면 파싱하지 않는다(integrity_mismatch).
  검증한 바로 그 바이트를 파서 프로세스에 넘긴다.
- 파일마다 별도 프로세스에서 제한 시간(기본 30초) 안에 파싱한다. 넘기면 프로세스를 종료하고 failed.
- 저장 직전에 첨부의 sha256이 그사이 바뀌었는지 다시 확인한다(바뀌었으면 저장하지 않고 건너뜀).
- 추출 텍스트는 개인정보를 제거한 뒤 저장한다. 첨부 1개 단위로 커밋한다.
"""

from __future__ import annotations

import multiprocessing
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.collector.sanitize import scrub_text
from backend.db import hashing
from backend.db.models import Attachment, Notice
from backend.db.repository import KST
from backend.parser.base import ParseLimits, ParseResult, parser_version
from backend.parser.hwpx import parse_hwpx
from backend.parser.pdf import parse_pdf

PARSEABLE = {"pdf", "hwpx"}


def parse_bytes(kind: str, data: bytes, limits: ParseLimits) -> ParseResult:
    if kind == "pdf":
        return parse_pdf(data, limits)
    if kind == "hwpx":
        return parse_hwpx(data, limits)
    raise ValueError(kind)


def _child_entry(conn, kind: str, data: bytes, limits: ParseLimits) -> None:
    """별도 프로세스에서 실행된다(spawn이 이름으로 찾을 수 있도록 모듈 최상위 함수)."""
    try:
        result = parse_bytes(kind, data, limits)
    except BaseException as e:  # noqa: BLE001 - 파서 내부 오류도 실패로 돌려준다
        result = ParseResult("failed", None, [f"parser_exception({type(e).__name__})"], parser_version(kind))
    try:
        conn.send(result.to_dict())
    finally:
        conn.close()


def run_isolated(kind: str, data: bytes, limits: ParseLimits, target: Callable = _child_entry) -> ParseResult:
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=target, args=(child, kind, data, limits), daemon=True)
    proc.start()
    child.close()
    payload, timed_out = None, False
    try:
        if parent.poll(limits.timeout_seconds):
            try:
                payload = parent.recv()
            except (EOFError, OSError):
                payload = None
        else:
            timed_out = True
    finally:
        if proc.is_alive():
            proc.terminate()
        proc.join(10)
        parent.close()
    if payload is None:
        reason = f"timeout:{limits.timeout_seconds:g}s" if timed_out else f"parser_crashed(exitcode={proc.exitcode})"
        return ParseResult("failed", None, [reason], parser_version(kind))
    return ParseResult.from_dict(payload)


def expected_version(file_type: str) -> str:
    return parser_version(file_type if file_type in PARSEABLE else "unsupported")


@dataclass(frozen=True)
class Target:
    id: int
    source_id: str
    filename: str
    file_type: str
    storage_path: str | None
    sha256: str


@dataclass
class ParseReport:
    selected: int = 0
    ok: int = 0
    partial: int = 0
    failed: int = 0
    unsupported: int = 0
    skipped: int = 0
    results: list[dict] = field(default_factory=list)


def select_targets(s: Session, *, retry_failed: bool = False, retry_partial: bool = False, outdated: bool = False,
                   all_: bool = False) -> list[Target]:
    rows = s.execute(select(Attachment, Notice.source_id).join(Notice, Notice.id == Attachment.notice_id)
                     .where(Attachment.download_status == "ok").order_by(Attachment.id)).all()
    out = []
    for a, source_id in rows:
        take = (all_ or a.parse_status == "pending"
                or (retry_failed and a.parse_status == "failed")
                or (retry_partial and a.parse_status == "partial")
                or (outdated and a.parser_version != expected_version(a.file_type)))
        if take:
            out.append(Target(a.id, source_id, a.filename, a.file_type, a.storage_path, a.sha256))
    return out


def _parse_one(t: Target, storage_root: Path, limits: ParseLimits, isolate: bool, target: Callable) -> ParseResult:
    kind = t.file_type if t.file_type in PARSEABLE else "unsupported"
    version = parser_version(kind)
    if kind == "unsupported":
        reason = "hwp_not_supported" if t.file_type == "hwp" else f"unsupported_type:{t.file_type}"
        return ParseResult("unsupported", None, [reason], version)
    if not t.storage_path:
        return ParseResult("failed", None, ["file_missing"], version)
    root = storage_root.resolve()
    path = (root / t.storage_path).resolve()
    if root not in path.parents:
        return ParseResult("failed", None, ["unsafe_storage_path"], version)
    if not path.is_file():
        return ParseResult("failed", None, ["file_missing"], version)
    if path.stat().st_size > limits.max_file_bytes:
        return ParseResult("failed", None, [f"file_too_large:{path.stat().st_size}"], version)
    data = path.read_bytes()
    if hashing.sha256_bytes(data) != t.sha256:
        return ParseResult("failed", None, ["integrity_mismatch"], version)
    return run_isolated(kind, data, limits, target) if isolate else parse_bytes(kind, data, limits)


def parse_attachments(session_factory: Callable[[], Session], storage_root: Path, *, retry_failed: bool = False,
                      retry_partial: bool = False, outdated: bool = False, all_: bool = False,
                      limits: ParseLimits = ParseLimits(), isolate: bool = True,
                      child_target: Callable = _child_entry,
                      now: Callable[[], datetime] | None = None) -> ParseReport:
    now = now or (lambda: datetime.now(KST))
    with session_factory() as s:
        targets = select_targets(s, retry_failed=retry_failed, retry_partial=retry_partial, outdated=outdated,
                                 all_=all_)
    report = ParseReport(selected=len(targets))
    for t in targets:
        result = _parse_one(t, Path(storage_root), limits, isolate, child_target)
        if result.status != "ok" and not result.reasons:
            result.reasons = ["unknown"]
        text = scrub_text(result.text) if result.text is not None and result.status in ("ok", "partial") else None
        with session_factory() as s:
            a = s.execute(select(Attachment).where(Attachment.id == t.id).with_for_update()).scalar_one_or_none()
            if a is None or a.sha256 != t.sha256 or a.download_status != "ok":
                report.skipped += 1
                report.results.append({"attachment_id": t.id, "source_id": t.source_id, "filename": t.filename,
                                       "status": "skipped", "reasons": ["changed_during_parse"]})
                continue
            a.parse_status = result.status
            a.extracted_text = text
            a.parse_error = "; ".join(result.reasons) if result.status != "ok" else None
            a.parser_version = result.parser_version
            a.parsed_at = now()
            s.commit()
        setattr(report, result.status, getattr(report, result.status) + 1)
        report.results.append({"attachment_id": t.id, "source_id": t.source_id, "filename": t.filename,
                               "status": result.status, "reasons": result.reasons,
                               "chars": len(text) if text else 0})
    return report
