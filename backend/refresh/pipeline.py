"""통합 갱신 실행(단계 연결·잠금·실행 기록).

- 중복 실행 방지: PostgreSQL advisory lock. 이미 실행 중이면 실행 기록 없이 끝난다(RefreshLocked).
  비정상 종료로 'running'으로 남은 기록은 다음 실행이 잠금을 얻은 뒤 failed(interrupted)로 정리한다.
- 단계: collect → parse → extract → detect. 수집이 실패하면 이후 단계를 하지 않는다.
  추출은 live일 때만 실제 호출하고(분석 없음·입력이 바뀐 공지만), 아니면 대상만 계산한다(dry-run).
  추출 실패는 기존 정상 분석을 덮어쓰지 않는다(추출기 규칙). 감지는 최신 분석만 비교하므로 실패·오래된 분석으로
  이전에 확인된 정보가 사라지지 않는다.
- 결과는 refresh_runs에 남긴다(오류는 종류·요약만, 비밀 값·입력값 없음).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from backend.changes.detect import DetectStateError, detect_changes, report_dict
from backend.db.models import RefreshRun
from backend.db.repository import KST

LOCK_KEY = 704_202_612_300  # 'contest-agent refresh' 고정 키


class RefreshLocked(RuntimeError):
    pass


@dataclass
class StepResult:
    status: str                      # ok | partial | failed | skipped
    summary: dict[str, Any] = field(default_factory=dict)
    gemini_calls: int = 0


@dataclass
class RefreshSteps:
    """각 단계는 StepResult를 돌려주는 함수. CLI가 실제 수집기·파서·추출기로 만들고, 테스트는 가짜를 넣는다."""
    collect: Callable[[], StepResult] | None
    parse: Callable[[], StepResult] | None
    extract: Callable[[bool], StepResult] | None  # 인자: live


@contextmanager
def advisory_lock(engine: Engine) -> Iterator[None]:
    with engine.connect() as conn:
        got = conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY}).scalar_one()
        if not got:
            raise RefreshLocked("다른 통합 갱신이 실행 중입니다.")
        try:
            yield
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_KEY})
            conn.commit()


def _safe_error(e: Exception) -> str:
    return f"{type(e).__name__}: {str(e)[:200]}"


def run_refresh(session_factory: Callable[[], Session], steps: RefreshSteps, *, enabled_sources: list[str],
                trigger: str, live: bool, lock: Callable[[], Any],
                now: Callable[[], datetime] = lambda: datetime.now(KST)) -> RefreshRun:
    with lock():
        with session_factory() as s:
            for r in s.execute(select(RefreshRun).where(RefreshRun.status == "running")).scalars():
                r.status, r.finished_at, r.error = "failed", now(), "interrupted: 이전 실행이 끝나지 않음"
            run = RefreshRun(trigger=trigger, live=live, status="running", started_at=now(), steps={})
            s.add(run)
            s.commit()
            run_id = run.id
        results: dict[str, StepResult] = {}
        error: str | None = None

        def call(name: str, fn: Callable[[], StepResult] | None) -> StepResult:
            if fn is None:
                return StepResult("skipped")
            try:
                return fn()
            except Exception as e:  # 단계 오류는 기록하고 이후 판단에 쓴다
                return StepResult("failed", {"error": _safe_error(e)})

        results["collect"] = call("collect", steps.collect)
        if results["collect"].status == "failed":
            error = "수집 실패로 이후 단계를 실행하지 않음"
            for k in ("parse", "extract", "detect"):
                results[k] = StepResult("skipped")
        else:
            results["parse"] = call("parse", steps.parse)
            results["extract"] = call("extract", (lambda: steps.extract(live)) if steps.extract else None)
            try:
                with session_factory() as s:
                    rep = detect_changes(s, enabled_sources, run_id=run_id, now=now())
                    s.commit()
                results["detect"] = StepResult("ok", report_dict(rep))
            except DetectStateError as e:
                results["detect"] = StepResult("failed", {"error": str(e)})
                error = str(e)
            except Exception as e:
                results["detect"] = StepResult("failed", {"error": _safe_error(e)})
                error = "변경 감지 실패"
        statuses = {k: r.status for k, r in results.items()}
        if statuses["collect"] == "failed" or statuses.get("detect") == "failed":
            final = "failed"
        elif "partial" in statuses.values() or "failed" in statuses.values():
            final = "partial"
        else:
            final = "ok"
        with session_factory() as s:
            run = s.get(RefreshRun, run_id)
            run.steps = {k: {"status": r.status, **r.summary} for k, r in results.items()}
            run.gemini_calls = sum(r.gemini_calls for r in results.values())
            run.status, run.finished_at, run.error = final, now(), error
            s.commit()
            return run
