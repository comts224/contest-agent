"""구조화 추출 파이프라인: 대상 선택 → 스냅샷 → 프롬프트 → Gemini → 검증 → notice_meta 저장.

대상
- ENABLED_SOURCES 출처의 공지 중 분석 결과가 없거나(no_meta) 입력이 바뀐(오래된 분석) 공지만 호출한다.
- 다운로드된 첨부가 아직 파싱 대기(pending)인 공지는 건너뛴다(파서를 먼저 실행).
- failed 결과도 저장하므로 자동으로 다시 호출하지 않는다. --retry-failed, --outdated(모델·프롬프트 버전 변경),
  --force(전체)는 명시적으로만.
저장
- 공지 1건 단위로 커밋한다. 저장 직전 입력 스냅샷을 다시 계산해 호출 중 원문이 바뀌었으면 버린다.
- API 장애·할당량 소진·예산 초과는 공지 탓이 아니므로 failed로 저장하지 않고 실행을 멈춘다(다음 실행에서 처리).
- 모델 응답이 스키마에 맞지 않으면 1번만 다시 요청하고, 그래도 안 되면 failed(invalid_response)로 저장한다.
  단, 기존 정상·부분 결과가 있으면 실패로 덮어쓰지 않는다(kept_previous).
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.db import hashing
from backend.db.models import CATEGORIES, Attachment, Notice, NoticeMeta
from backend.db.repository import KST, current_analysis_input, deadline_at, meta_staleness
from backend.extractor.llm import BlockedResponse, BudgetExceeded, LLMClient, LLMError, LLMResponse
from backend.extractor.prompt import (PROMPT_VERSION, RETRY_NOTE, AttachmentInput, BuiltPrompt, NoticeInput,
                                      build_prompt)
from backend.extractor.schema import Extraction
from backend.extractor.validate import Validated, validate

EXTRACTOR = "gemini"
# 유료 등급 환산 단가(USD / 1M 토큰, 입력·출력). 2026-12-26 공식 가격 페이지 기준, 2027-01-01 인상분 반영.
# 무료 등급 사용 중에는 실제 비용이 0이며, 이 값은 참고용 추정에만 쓴다.
PRICES = {
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-3.8-flash": (1.50, 7.50),
    "gemini-3.6-flash": (1.50, 7.50),
    "gemini-4-hydrogen": (1.50, 7.50),
}
EST_OUTPUT_TOKENS = 900  # 1회 응답 추정치(내부 추론 토큰 제외)


@dataclass
class Target:
    notice_id: int
    source_id: str
    reasons: list[str]


@dataclass
class ExtractReport:
    selected: int = 0
    ok: int = 0
    partial: int = 0
    failed: int = 0
    skipped: list[dict[str, Any]] = field(default_factory=list)
    stopped: str | None = None
    api_requests: int = 0
    dry_run: bool = False
    estimate: dict[str, Any] | None = None
    results: list[dict[str, Any]] = field(default_factory=list)


def notice_input(s: Session, n: Notice) -> NoticeInput:
    atts = s.execute(select(Attachment).where(Attachment.notice_id == n.id)).scalars().all()
    return NoticeInput(title=n.title, body_text=n.body_text, posted_at=n.posted_at, site_category=n.site_category,
                       attachments=[AttachmentInput(a.filename, a.download_status, a.parse_status, a.extracted_text,
                                                    a.parse_error) for a in atts])


def select_targets(s: Session, enabled_sources: list[str], model: str, *, retry_failed: bool = False,
                   outdated: bool = False, force: bool = False, source_ids: list[str] | None = None,
                   ) -> tuple[list[Target], list[dict[str, Any]]]:
    """source_ids를 주면 그 공지만 대상으로 한다(다른 공지는 건드리지 않음). 최신 결과도 다시 분석하려면 force."""
    if not enabled_sources:
        raise ValueError("enabled_sources가 비어 있음")
    stmt = select(Notice).where(Notice.source.in_(enabled_sources))
    if source_ids is not None:
        if not source_ids:
            raise ValueError("source_ids가 비어 있음")
        stmt = stmt.where(Notice.source_id.in_(source_ids))
    notices = s.execute(stmt.order_by(Notice.source, Notice.source_id)).scalars().all()
    targets, skipped = [], []
    for n in notices:
        pending = s.execute(select(Attachment.filename).where(
            Attachment.notice_id == n.id, Attachment.download_status == "ok",
            Attachment.parse_status == "pending")).scalars().all()
        if pending:
            skipped.append({"source_id": n.source_id, "reason": "attachments_not_parsed:" + ",".join(sorted(pending))})
            continue
        stale = meta_staleness(s, n.id)
        m = s.get(NoticeMeta, n.id)
        reasons: list[str] = []
        if stale:
            reasons = stale
        elif force:
            reasons = ["force"]
        elif m is not None and m.extraction_status == "failed" and retry_failed:
            reasons = ["retry_failed"]
        elif m is not None and outdated and (m.model, m.prompt_version) != (model, PROMPT_VERSION):
            reasons = [f"outdated:{m.model}/{m.prompt_version}"]
        if reasons:
            targets.append(Target(n.id, n.source_id, reasons))
    return targets, skipped


def _parse(resp: LLMResponse) -> Extraction | None:
    if not resp.text:
        return None
    try:
        return Extraction.model_validate_json(resp.text)
    except (ValidationError, ValueError):
        return None


@dataclass
class Outcome:
    validated: Validated | None
    failure: str | None
    usage: dict[str, int]
    raw: list[str | None] = field(default_factory=list)  # 모델 원본 응답(디버그 덤프용, DB에는 저장하지 않음)


def extract_one(client: LLMClient, prompt: BuiltPrompt, posted_at) -> Outcome:
    """API 장애·할당량·예산 오류는 그대로 올린다(호출한 쪽이 실행을 멈춤)."""
    usage = {"input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "calls": 0}
    raw: list[str | None] = []
    user = prompt.user
    for attempt in range(2):
        try:
            resp = client.generate(prompt.system, user, Extraction)
        except BlockedResponse as e:
            usage["calls"] += 1
            return Outcome(None, f"blocked:{e}", usage, raw)
        usage["calls"] += 1
        for k in ("input_tokens", "output_tokens", "thinking_tokens"):
            usage[k] += getattr(resp, k) or 0
        raw.append(resp.text)
        ex = _parse(resp)
        if ex is not None:
            return Outcome(validate(ex, prompt.documents, prompt.attachment_status, posted_at), None, usage, raw)
        user = prompt.user + RETRY_NOTE
    return Outcome(None, "invalid_response", usage, raw)


def _category(site_category: str | None) -> str:
    return site_category if site_category in CATEGORIES else "기타"


def _save(s: Session, n: Notice, snapshot: dict[str, Any], model: str, out: Outcome, now: datetime) -> None:
    v = out.validated
    m = s.get(NoticeMeta, n.id) or NoticeMeta(notice_id=n.id)
    m.category = _category(n.site_category)
    m.extractor, m.model, m.prompt_version, m.extracted_at = EXTRACTOR, model, PROMPT_VERSION, now
    m.analysis_input, m.analysis_input_hash = snapshot, hashing.analysis_input_hash(snapshot)
    m.usage = out.usage
    if v is None:
        m.apply_type, m.apply_start_date, m.apply_start_time = "unknown", None, None
        m.apply_end_date, m.apply_end_time, m.apply_end_time_specified, m.apply_end_at = None, None, False, None
        m.eligibility, m.eligibility_source = {}, "unknown"
        m.required_documents, m.documents_source = [], "unknown"
        m.capacity = m.apply_method = m.summary = None
        m.evidence, m.conflicts = [], []
        m.field_status = {"error": out.failure}
        m.extraction_status = "failed"
    else:
        m.apply_type = v.apply_type
        m.apply_start_date, m.apply_start_time = v.apply_start_date, v.apply_start_time
        m.apply_end_date, m.apply_end_time = v.apply_end_date, v.apply_end_time
        m.apply_end_time_specified = v.apply_end_time is not None
        m.apply_end_at = deadline_at(v.apply_end_date, v.apply_end_time)
        m.eligibility, m.eligibility_source = v.eligibility, v.eligibility_source
        m.required_documents, m.documents_source = v.required_documents, v.documents_source
        m.capacity, m.apply_method, m.summary = v.capacity, v.apply_method, v.summary
        m.evidence, m.conflicts, m.field_status = v.evidence, v.conflicts, v.field_status
        m.extraction_status = v.extraction_status
    s.add(m)


def estimate_tokens(text: str) -> int:
    """대략적 토큰 추정(실제 API의 토큰 계산을 부르지 않음): 한글 1.2자당 1토큰, 그 밖은 3.5자당 1토큰."""
    hangul = sum(1 for ch in text if "\uac00" <= ch <= "\ud7a3")
    return math.ceil(hangul / 1.2 + (len(text) - hangul) / 3.5)


def _estimate(prompts: list[BuiltPrompt], model: str) -> dict[str, Any]:
    schema_tokens = estimate_tokens(json.dumps(Extraction.model_json_schema(), ensure_ascii=False))
    inp = sum(estimate_tokens(p.system) + estimate_tokens(p.user) + schema_tokens for p in prompts)
    out = EST_OUTPUT_TOKENS * len(prompts)
    price = PRICES.get(model)
    est: dict[str, Any] = {"model": model, "calls_min": len(prompts), "calls_max_with_reask": 2 * len(prompts),
                           "input_tokens": inp, "output_tokens": out, "free_tier_cost_usd": 0}
    if price:
        est["paid_equivalent_usd"] = round(inp / 1e6 * price[0] + out / 1e6 * price[1], 4)
        est["paid_equivalent_usd_with_reask"] = round(2 * est["paid_equivalent_usd"], 4)
    else:
        est["paid_equivalent_usd"] = None
    return est


def run_extraction(session_factory: Callable[[], Session], client: LLMClient | None, *, model: str,
                   enabled_sources: list[str], dry_run: bool = False, retry_failed: bool = False,
                   outdated: bool = False, force: bool = False, limit: int | None = None,
                   source_ids: list[str] | None = None, dump_path: Path | None = None,
                   now: datetime | None = None) -> ExtractReport:
    report = ExtractReport(dry_run=dry_run)
    with session_factory() as s:
        targets, skipped = select_targets(s, enabled_sources, model, retry_failed=retry_failed,
                                          outdated=outdated, force=force, source_ids=source_ids)
    report.skipped = skipped
    if limit is not None:
        targets = targets[:limit]
    report.selected = len(targets)

    if dry_run:
        prompts = []
        with session_factory() as s:
            for t in targets:
                n = s.get(Notice, t.notice_id)
                prompts.append(build_prompt(notice_input(s, n)))
                report.results.append({"source_id": t.source_id, "reasons": t.reasons})
        report.estimate = _estimate(prompts, model)
        return report
    if client is None:
        raise ValueError("client가 필요함(dry_run이 아닐 때)")

    for t in targets:
        with session_factory() as s:
            n = s.get(Notice, t.notice_id)
            snapshot = current_analysis_input(s, n.id)
            ni = notice_input(s, n)
        prompt = build_prompt(ni)
        try:
            out = extract_one(client, prompt, ni.posted_at)
        except BudgetExceeded as e:
            report.stopped = f"budget_exceeded:{e}"
            break
        except LLMError as e:
            report.stopped = f"{e.kind}:{e}"
            report.results.append({"source_id": t.source_id, "status": "not_saved", "reason": report.stopped})
            break
        finally:
            report.api_requests = getattr(getattr(client, "budget", None), "used_run", report.api_requests)
        if dump_path is not None:
            dump_path.parent.mkdir(parents=True, exist_ok=True)
            with open(dump_path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"source_id": t.source_id, "model": client.model, "prompt_version": PROMPT_VERSION,
                                    "raw": out.raw}, ensure_ascii=False) + "\n")
        with session_factory() as s:
            n = s.execute(select(Notice).where(Notice.id == t.notice_id).with_for_update()).scalar_one()
            if hashing.analysis_input_hash(current_analysis_input(s, n.id)) != hashing.analysis_input_hash(snapshot):
                report.skipped.append({"source_id": t.source_id, "reason": "changed_during_extraction"})
                continue
            prev = s.get(NoticeMeta, n.id)
            if out.validated is None and prev is not None and prev.extraction_status != "failed":
                # 기존 정상·부분 결과를 실패로 덮어쓰지 않는다(입력이 바뀌었다면 다음 실행에서 다시 시도).
                report.skipped.append({"source_id": t.source_id, "reason": f"kept_previous:{out.failure}"})
                report.results.append({"source_id": t.source_id, "status": "kept_previous",
                                       "detail": out.failure, "usage": out.usage})
                continue
            _save(s, n, snapshot, client.model, out, now or datetime.now(KST))
            s.commit()
        status = "failed" if out.validated is None else out.validated.extraction_status
        setattr(report, status, getattr(report, status) + 1)
        report.results.append({"source_id": t.source_id, "status": status,
                               "reasons": t.reasons,
                               "detail": out.failure if out.validated is None else (out.validated.issues or None),
                               "usage": out.usage})
    return report


def report_dict(r: ExtractReport) -> dict[str, Any]:
    return asdict(r)
