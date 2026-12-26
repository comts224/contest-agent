"""추출 결과 채점(평가 전용). 정답 데이터는 이 모듈과 테스트에서만 읽는다.

입력
- truth: eval/truth/mock_notices_truth.json의 공지 1건
- meta: notice_meta 1행을 dict로 바꾼 것(날짜는 date 또는 ISO 문자열)

지표
- 신청 기간: 유형(period/rolling), 시작일, 마감일, 마감 시각(없음도 맞혀야 함), 시각 명시 여부
- 지원 자격·제출 서류: 항목 재현율·정밀도(공백·문장부호를 뺀 뒤 포함 관계 또는 유사도 0.75 이상이면 일치)
- 조건 종류(학과·학년·재학 상태 등) 재현율·정밀도
- 손상 첨부에만 있는 정보: 자격·서류를 '확정'하거나 정답 항목을 만들어 내면 fabrication
- 누락 구분: 손상 첨부에만 있어 확인할 수 없는 정보(misses_unverifiable)와 실제 추출 오류(misses_extraction_error)
"""

from __future__ import annotations

import re
from datetime import date, time
from difflib import SequenceMatcher
from typing import Any

KIND_MAP = {"department": "departments", "year": "years"}
_STRIP = re.compile(r"[\s()\[\]·,.\-~:「」『』/]")


def _n(s: str) -> str:
    return _STRIP.sub("", s or "")


def item_match(a: str, b: str) -> bool:
    x, y = _n(a), _n(b)
    if not x or not y:
        return False
    return x in y or y in x or SequenceMatcher(None, x, y).ratio() >= 0.75


def _pr(truth_items: list[str], got_items: list[str]) -> dict[str, Any]:
    hit_t = sum(1 for t in truth_items if any(item_match(t, g) for g in got_items))
    hit_g = sum(1 for g in got_items if any(item_match(t, g) for t in truth_items))
    return {"truth": len(truth_items), "got": len(got_items), "truth_found": hit_t, "got_correct": hit_g}


def _d(v: Any) -> str | None:
    if v is None:
        return None
    return v.isoformat() if isinstance(v, date) else str(v)


def _t(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, time):
        return v.strftime("%H:%M")
    return str(v)[:5]


def corrupt_only(truth: dict[str, Any], what: str) -> bool:
    """정보(eligibility|documents)가 손상 첨부에만 있으면 True."""
    key = "eligibility_in" if what == "eligibility" else "documents_in"
    if truth[key] != "attachment":
        return False
    holders = [a for a in truth["attachments"] if what in a["contains"]]
    return bool(holders) and all(a["corrupt"] for a in holders)


def score_notice(truth: dict[str, Any], meta: dict[str, Any] | None) -> dict[str, Any]:
    r: dict[str, Any] = {"id": truth["id"], "analyzed": meta is not None}
    if meta is None or meta.get("extraction_status") == "failed":
        r["failed"] = True
        return r
    start = (truth.get("apply_start") or {})
    end = (truth.get("apply_end") or {})
    r["apply_type"] = meta.get("apply_type") == truth["apply_type"]
    r["start_date"] = _d(meta.get("apply_start_date")) == start.get("date")
    r["end_date"] = _d(meta.get("apply_end_date")) == end.get("date")
    r["end_time"] = _t(meta.get("apply_end_time")) == end.get("time")
    r["end_time_specified"] = bool(meta.get("apply_end_time_specified")) == (end.get("time") is not None)

    fs = meta.get("field_status") or {}
    elig_items = [i["text"] for i in (meta.get("eligibility") or {}).get("items", [])]
    doc_items = [i["text"] for i in meta.get("required_documents") or []]
    for name, truth_items, got, what in (("eligibility", truth["eligibility"], elig_items, "eligibility"),
                                         ("documents", truth["required_documents"], doc_items, "documents")):
        status = (fs.get("eligibility" if name == "eligibility" else "required_documents") or {}).get("status")
        r[name] = _pr(truth_items, got)
        r[name]["status"] = status
        if corrupt_only(truth, what):
            fabricated = r[name]["got_correct"] > 0 or status == "confirmed"
            r[name]["corrupt_only"] = True
            r[name]["fabricated"] = fabricated
        if not truth_items:
            r[name]["empty_ok"] = not got

    truth_kinds = {k for k, v in (truth.get("conditions") or {}).items() if v}
    got_kinds = {KIND_MAP.get(c["kind"], c["kind"]) for c in (meta.get("eligibility") or {}).get("conditions", [])}
    r["conditions"] = {"truth": sorted(truth_kinds), "got": sorted(got_kinds),
                       "truth_found": len(truth_kinds & got_kinds), "got_correct": len(got_kinds & truth_kinds),
                       "got_total": len(got_kinds)}
    issues = fs.get("issues") or []
    r["dropped_evidence"] = sum(1 for i in issues if i.startswith(("evidence_not_found", "unknown_source",
                                                                    "date_not_in_quote", "weekday_mismatch",
                                                                    "suspicious_quote")))
    r["extraction_status"] = meta.get("extraction_status")
    return r


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    done = [r for r in rows if not r.get("failed")]
    out: dict[str, Any] = {"notices": len(rows), "analyzed": len(done),
                           "failed_or_missing": len(rows) - len(done)}

    def rate(key: str) -> float | None:
        return round(sum(1 for r in done if r[key]) / len(done), 3) if done else None

    for k in ("apply_type", "start_date", "end_date", "end_time", "end_time_specified"):
        out[f"{k}_accuracy"] = rate(k)
    for name in ("eligibility", "documents"):
        t = sum(r[name]["truth"] for r in done)
        g = sum(r[name]["got"] for r in done)
        out[f"{name}_recall"] = round(sum(r[name]["truth_found"] for r in done) / t, 3) if t else None
        out[f"{name}_precision"] = round(sum(r[name]["got_correct"] for r in done) / g, 3) if g else None
        empties = [r[name]["empty_ok"] for r in done if "empty_ok" in r[name]]
        out[f"{name}_empty_correct"] = f"{sum(empties)}/{len(empties)}"
        out[f"{name}_fabricated_from_corrupt"] = [r["id"] for r in done if r[name].get("fabricated")]
        # 누락 구분: 손상 첨부에만 있어 확인할 수 없는 정보(정상 처리) vs 실제 추출 오류
        unverifiable = sum(r[name]["truth"] - r[name]["truth_found"] for r in done if r[name].get("corrupt_only"))
        real_miss = sum(r[name]["truth"] - r[name]["truth_found"] for r in done if not r[name].get("corrupt_only"))
        wrong = sum(r[name]["got"] - r[name]["got_correct"] for r in done)
        tv = sum(r[name]["truth"] for r in done if not r[name].get("corrupt_only"))
        out[f"{name}_misses_unverifiable"] = unverifiable
        out[f"{name}_misses_extraction_error"] = real_miss
        out[f"{name}_unmatched_outputs"] = wrong
        out[f"{name}_recall_verifiable_only"] = round(
            sum(r[name]["truth_found"] for r in done if not r[name].get("corrupt_only")) / tv, 3) if tv else None
    ct = sum(len(r["conditions"]["truth"]) for r in done)
    cg = sum(r["conditions"]["got_total"] for r in done)
    out["condition_kind_recall"] = round(sum(r["conditions"]["truth_found"] for r in done) / ct, 3) if ct else None
    out["condition_kind_precision"] = round(sum(r["conditions"]["got_correct"] for r in done) / cg, 3) if cg else None
    out["dropped_evidence_total"] = sum(r["dropped_evidence"] for r in done)
    out["status_counts"] = {s: sum(1 for r in done if r["extraction_status"] == s) for s in ("ok", "partial")}
    return out
