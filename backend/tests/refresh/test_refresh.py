"""통합 갱신: 단계 연결·중복 실행 방지·실패 처리·실행 기록(실제 수집·Gemini 없음, 가짜 단계)."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select

from backend.db.models import NoticeChange, NoticeSnapshot, RefreshRun
from backend.db.repository import KST, upsert_notice
from backend.refresh.pipeline import RefreshLocked, RefreshSteps, StepResult, advisory_lock, run_refresh

pytestmark = pytest.mark.usefixtures("migrated")
T = [datetime(2026, 12, 30, 7, 0, tzinfo=KST)]


def clock():
    T[0] += timedelta(seconds=1)
    return T[0]


def go(factory, steps, live=False, trigger="manual", lock=nullcontext):
    return run_refresh(factory, steps, enabled_sources=["mock_site"], trigger=trigger, live=live, lock=lock, now=clock)


def add(factory, sid, when):
    with factory() as s:
        upsert_notice(s, source="mock_site", source_id=sid, url="u", title=f"공지 {sid}", body_html="<p>b</p>",
                      body_text="b", now=when)
        s.commit()


def test_full_run_records_steps_and_baseline(session_factory):
    add(session_factory, "9001", T[0])
    seen = []
    steps = RefreshSteps(lambda: (seen.append("collect"), StepResult("ok", {"notices_new": 1}))[1],
                         lambda: (seen.append("parse"), StepResult("ok"))[1],
                         lambda live: (seen.append(f"extract:{live}"), StepResult("ok", {"selected": 1}, 1))[1])
    run = go(session_factory, steps, live=True)
    assert seen == ["collect", "parse", "extract:True"]
    assert run.status == "ok" and run.gemini_calls == 1 and run.finished_at is not None
    assert run.steps["detect"]["baseline"] is True and run.steps["detect"]["snapshots_after"] == 1
    with session_factory() as s:
        assert s.execute(select(func.count()).select_from(NoticeChange)).scalar_one() == 0


def test_second_run_detects_new_notice(session_factory):
    add(session_factory, "9001", T[0])
    noop = RefreshSteps(lambda: StepResult("ok"), lambda: StepResult("ok"), lambda live: StepResult("ok"))
    go(session_factory, noop)
    add(session_factory, "9002", T[0] + timedelta(minutes=5))
    run = go(session_factory, noop)
    assert run.steps["detect"]["new"] == 1


def test_collect_failure_skips_later_steps_and_detection(session_factory):
    called = []
    steps = RefreshSteps(lambda: (_ for _ in ()).throw(ConnectionError("mock server down")),
                         lambda: called.append("parse"), lambda live: called.append("extract"))
    run = go(session_factory, steps)
    assert run.status == "failed" and called == []
    assert run.steps["collect"]["status"] == "failed" and "ConnectionError" in run.steps["collect"]["error"]
    assert run.steps["detect"]["status"] == "skipped"
    with session_factory() as s:
        assert s.execute(select(func.count()).select_from(NoticeSnapshot)).scalar_one() == 0


def test_extract_stop_makes_run_partial_but_detection_still_runs(session_factory):
    add(session_factory, "9001", T[0])
    steps = RefreshSteps(lambda: StepResult("ok"), lambda: StepResult("ok"),
                         lambda live: StepResult("partial", {"stopped": "quota_daily"}, 2))
    run = go(session_factory, steps, live=True)
    assert run.status == "partial" and run.gemini_calls == 2 and run.steps["detect"]["status"] == "ok"


def test_detect_state_error_fails_run_without_recording(session_factory):
    add(session_factory, "9001", T[0])
    with session_factory() as s:
        s.add(RefreshRun(trigger="manual", live=False, status="ok", started_at=T[0] - timedelta(hours=2),
                         finished_at=T[0] - timedelta(hours=1), steps={"detect": {"snapshots_after": 5}}))
        s.commit()
    run = go(session_factory, RefreshSteps(None, None, None), trigger="baseline")
    assert run.status == "failed" and "모든 공지를 신규로 판단하지 않고" in run.error


def test_interrupted_running_record_is_closed_by_next_run(session_factory):
    with session_factory() as s:
        s.add(RefreshRun(trigger="scheduled", live=False, status="running", started_at=T[0] - timedelta(hours=1)))
        s.commit()
    go(session_factory, RefreshSteps(None, None, None), trigger="baseline")
    with session_factory() as s:
        old = s.execute(select(RefreshRun).where(RefreshRun.trigger == "scheduled")).scalar_one()
        assert old.status == "failed" and old.error.startswith("interrupted")


def test_lock_busy_prevents_run_and_records_nothing(session_factory):
    @contextmanager
    def busy():
        raise RefreshLocked("다른 통합 갱신이 실행 중입니다.")
        yield

    with pytest.raises(RefreshLocked):
        go(session_factory, RefreshSteps(None, None, None), lock=busy)
    with session_factory() as s:
        assert s.execute(select(func.count()).select_from(RefreshRun)).scalar_one() == 0


def test_postgres_advisory_lock_is_exclusive(migrated):
    with advisory_lock(migrated):
        with pytest.raises(RefreshLocked):
            with advisory_lock(migrated):
                pass
    with advisory_lock(migrated):  # 풀린 뒤에는 다시 얻을 수 있다
        pass


def test_cli_baseline_once_and_argument_checks(session_factory, migrated, monkeypatch, capsys):
    import backend.refresh.run as cli

    monkeypatch.setattr(cli, "get_engine", lambda: migrated)
    monkeypatch.setattr(cli, "sessionmaker", lambda **kw: session_factory)
    monkeypatch.setattr(cli.config, "enabled_sources", lambda: ["mock_site"])
    add(session_factory, "9001", T[0])
    assert cli.main(["--baseline"]) == 0
    assert '"baseline": true' in capsys.readouterr().out
    assert cli.main(["--baseline"]) == 4                      # 기준점은 한 번만
    assert cli.main([]) == 4                                  # --source 필요
    assert cli.main(["--baseline", "--live"]) == 4
    assert cli.main(["--source", "mock_site", "--max-calls", "0"]) == 4
    with advisory_lock(migrated):                             # 다른 실행이 잠금을 잡고 있으면 3
        assert cli.main(["--source", "mock_site"]) == 3
    with session_factory() as s:
        assert s.execute(select(func.count()).select_from(RefreshRun)).scalar_one() == 1
