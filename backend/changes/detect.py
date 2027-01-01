"""중요 변경 감지: 공지별 직전 값(notice_snapshots)과 현재 관측값을 비교해 notice_changes에 기록한다.

원칙
- 기준점: 스냅샷이 하나도 없고 이전에 감지한 기록도 없으면, 이번 실행은 기준점만 만들고 알림은 기록하지 않는다.
  스냅샷이 없는데 이전 감지 기록이 있으면(기록을 읽지 못한 상태) 모든 공지를 신규로 보지 않고 멈춘다(DetectStateError).
- 신규 공지: 기준점 이후 처음 수집된 공지만 'new'로 1번 기록한다. 기준점 이전부터 있던 공지는 조용히 스냅샷만 만든다.
  나중에 분석이 채워지는 것은 변경으로 보지 않는다.
- 확인된 값 보호: 직전 값이 확인된(verified) 값이고 새 관측값이 확인되지 않은(불완전·충돌) 값이면, 변경을 '확인 필요'로
  기록하되 직전 값은 바꾸지 않는다(pending에만 표시). 같은 미확인 값이 다시 관측되면 다시 기록하지 않는다.
- 중복 방지와 재발생: 스냅샷이 바뀔 때마다 revision이 오르고, 지문(fingerprint)에 바뀌기 전 revision을 넣는다.
  같은 변경을 두 번 기록하지 않으면서(UNIQUE(notice_id, fingerprint)), A→B→A→B처럼 실제로 다시 일어난 변경은 기록한다.
- 한 번의 감지는 한 트랜잭션이다(호출한 쪽이 commit). 통합 갱신 명령의 잠금으로 동시에 한 번만 실행된다.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from backend.changes.snapshot import FIELDS, SNAPSHOT_VERSION, describe, observe, same
from backend.db.models import Notice, NoticeChange, NoticeSnapshot, RefreshRun


class DetectStateError(RuntimeError):
    """기준점 기록을 읽을 수 없는 등, 신규·변경을 안전하게 판단할 수 없는 상태."""


@dataclass
class DetectReport:
    status: str = "ok"
    baseline: bool = False
    notices: int = 0
    new: int = 0
    updated: int = 0
    unverified: int = 0
    adopted: int = 0
    snapshots_created: int = 0
    snapshots_updated: int = 0
    duplicates_skipped: int = 0
    snapshots_after: int = 0


def _sha(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                                     default=str).encode("utf-8")).hexdigest()


def _initial_fields(obs) -> dict[str, Any]:
    return {f: {"value": o.value, "verified": o.verified} for f, o in obs.fields.items() if o.observed}


def _snapshot_doc(fields: dict[str, Any]) -> dict[str, Any]:
    return {"version": SNAPSHOT_VERSION, "fields": fields}


def _had_detection_before(s: Session) -> bool:
    rows = s.execute(select(RefreshRun.steps).where(RefreshRun.status.in_(("ok", "partial")))).scalars().all()
    return any(((st or {}).get("detect") or {}).get("snapshots_after", 0) > 0 for st in rows)


def _record(s: Session, *, notice_id: int, run_id: int | None, now: datetime, change_type: str,
            changes: list[dict[str, Any]], fingerprint: str, revision_before: int | None) -> bool:
    stmt = (insert(NoticeChange).values(notice_id=notice_id, refresh_run_id=run_id, detected_at=now,
                                        change_type=change_type, changes=changes,
                                        verified=all(c["verified"] for c in changes), fingerprint=fingerprint,
                                        revision_before=revision_before)
            .on_conflict_do_nothing(index_elements=["notice_id", "fingerprint"]).returning(NoticeChange.id))
    return s.execute(stmt).scalar_one_or_none() is not None


def compare_fields(stored_fields: dict[str, Any], obs) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """(새 스냅샷 필드, 기록할 변경 목록). stored_fields는 바꾸지 않는다."""
    new_fields = copy.deepcopy(stored_fields)
    changes: list[dict[str, Any]] = []
    for f in FIELDS:
        o = obs.fields[f]
        if not o.observed:
            continue  # 분석이 최신이 아니면 비교하지 않고 직전 값을 유지
        st = new_fields.get(f)
        if st is None:  # 처음 관측(분석이 나중에 채워짐): 변경이 아님
            new_fields[f] = {"value": o.value, "verified": o.verified}
            continue
        if same(f, st["value"], o.value):
            if "pending" in st:
                del st["pending"]
            if o.verified and not st["verified"]:  # 같은 값이 이번에 확인됨
                st["verified"], st["value"] = True, o.value
            continue  # 같은 값이면 직전 값을 그대로 둔다(표현 차이로 기준이 흔들리지 않게)
        if o.verified or not st["verified"]:
            changes.append(describe(f, st["value"], o.value, o.verified))
            new_fields[f] = {"value": o.value, "verified": o.verified}
        else:  # 확인된 값 → 확인되지 않은 값: 직전 값은 보존하고 '확인 필요'로만 기록
            if "pending" in st and same(f, st["pending"], o.value):
                continue
            changes.append(describe(f, st["value"], o.value, False))
            st["pending"] = o.value
    return new_fields, changes


def detect_changes(s: Session, enabled_sources: list[str], *, run_id: int | None, now: datetime) -> DetectReport:
    if not enabled_sources:
        raise ValueError("enabled_sources가 비어 있음")
    rep = DetectReport()
    notices = s.execute(select(Notice).where(Notice.source.in_(enabled_sources)).order_by(Notice.id)).scalars().all()
    snaps = {x.notice_id: x for x in s.execute(select(NoticeSnapshot)).scalars()}
    rep.notices = len(notices)
    if not snaps:
        if _had_detection_before(s):
            raise DetectStateError("이전 감지 기록은 있는데 기준점(스냅샷)을 읽지 못했습니다. "
                                   "모든 공지를 신규로 판단하지 않고 멈춥니다.")
        rep.baseline = True
    baseline_at = s.execute(select(func.min(NoticeSnapshot.taken_at))).scalar_one_or_none()
    for n in notices:
        obs = observe(s, n)
        snap = snaps.get(n.id)
        if snap is None:
            fields = _initial_fields(obs)
            doc = _snapshot_doc(fields)
            s.add(NoticeSnapshot(notice_id=n.id, snapshot=doc, snapshot_version=SNAPSHOT_VERSION,
                                 snapshot_hash=_sha(doc), revision=1, analysis_input_hash=obs.analysis_input_hash,
                                 taken_at=now, updated_at=now, refresh_run_id=run_id))
            rep.snapshots_created += 1
            if not rep.baseline and baseline_at is not None and n.first_seen_at >= baseline_at:
                if _record(s, notice_id=n.id, run_id=run_id, now=now, change_type="new", changes=[],
                           fingerprint=_sha([n.id, "new"]), revision_before=None):
                    rep.new += 1
                else:
                    rep.duplicates_skipped += 1
            else:
                rep.adopted += 0 if rep.baseline else 1
            continue
        stored = (snap.snapshot or {}).get("fields") or {}
        new_fields, changes = compare_fields(stored, obs)
        if changes:
            fp = _sha([n.id, snap.revision, sorted((c["field"], _sha(c["after"])) for c in changes)])
            if _record(s, notice_id=n.id, run_id=run_id, now=now, change_type="updated", changes=changes,
                       fingerprint=fp, revision_before=snap.revision):
                rep.updated += 1
                rep.unverified += 0 if all(c["verified"] for c in changes) else 1
            else:
                rep.duplicates_skipped += 1
        doc = _snapshot_doc(new_fields)
        h = _sha(doc)
        if h != snap.snapshot_hash or obs.analysis_input_hash != snap.analysis_input_hash:
            if h != snap.snapshot_hash:
                snap.revision += 1
            snap.snapshot, snap.snapshot_hash = doc, h
            snap.analysis_input_hash, snap.updated_at, snap.refresh_run_id = obs.analysis_input_hash, now, run_id
            rep.snapshots_updated += 1
    s.flush()
    rep.snapshots_after = s.execute(select(func.count()).select_from(NoticeSnapshot)).scalar_one()
    return rep


def report_dict(r: DetectReport) -> dict[str, Any]:
    return asdict(r)
