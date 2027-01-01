"""가상 공지 데이터 빌드.

source.py(작성 원본)에서 두 종류의 파일을 따로 만든다.
  1) mock_site/data/notices.json, mock_site/data/scenarios/updated.json
     → 가상 서버가 읽는 공개 데이터. 정답(truth) 필드는 들어가지 않는다.
  2) eval/truth/mock_notices_truth.json
     → 평가 전용 정답. 서버·크롤러·서비스·Agent는 읽지 않는다.
  3) 시연용 day2 시나리오: mock_site/data/scenarios/day2.json(공개) + eval/truth/scenario_day2_truth.json(정답).
     기존 파일(1·2)의 내용은 바뀌지 않는다.

실행: .venv\\Scripts\\python -m tools.mock_data.build
"""

from __future__ import annotations

import copy
import html
import json
import re
from datetime import date
from pathlib import Path

from tools.mock_data.source import (ELIGIBILITY, ELIGIBILITY_DAY2, NOTICES, PERSONAS, REFERENCE_DATE_DEFAULT,
                                    SCENARIO_DAY2, SCENARIO_UPDATED)

ROOT = Path(__file__).resolve().parents[2]
SITE_DATA = ROOT / "mock_site" / "data"
TRUTH_DIR = ROOT / "eval" / "truth"

WEEKDAYS = "월화수목금토일"
TIMEZONE = "Asia/Seoul"
KST_OFFSET = "+09:00"  # Asia/Seoul은 일광절약시간이 없어 항상 +09:00


# ───────────────────────── 날짜 표기 ─────────────────────────
def _d(s: str) -> date:
    return date.fromisoformat(s)


def wd(s: str) -> str:
    return WEEKDAYS[_d(s).weekday()]


def dot_full(s: str) -> str:  # 2026. 12. 1.(화)
    x = _d(s)
    return f"{x.year}. {x.month}. {x.day}.({wd(s)})"


def _time_hm(t: str | None) -> str:
    return f" {t}" if t else ""


def _time_kor(t: str | None) -> str:  # 17:00 → 17시, 23:59 → 23시 59분
    if not t:
        return ""
    h, m = t.split(":")
    return f" {int(h)}시" if m == "00" else f" {int(h)}시 {int(m)}분"


def format_period(p: dict) -> str:
    if p["type"] == "rolling":
        return p["text"]
    (sd, st), (ed, et) = p["start"], p["end"]
    fmt = p["fmt"]
    if fmt == "F1":
        return f"{dot_full(sd)}{_time_hm(st)} ~ {dot_full(ed)}{_time_hm(et)}"
    if fmt == "F2":
        return f"{sd}{_time_hm(st)} ~ {ed}{_time_hm(et)}"
    if fmt == "F3":
        a, b = _d(sd), _d(ed)
        return (f"{a.month}월 {a.day}일({wd(sd)}){_time_kor(st)}부터 "
                f"{b.month}월 {b.day}일({wd(ed)}){_time_kor(et)}까지")
    if fmt == "F4":
        return f"{sd.replace('-', '.')}{_time_hm(st)} ~ {ed.replace('-', '.')}{_time_hm(et)}"
    if fmt == "F5":
        a, b = _d(sd), _d(ed)
        return (f"{a.year}년 {a.month}월 {a.day}일{_time_kor(st)} ~ "
                f"{b.year}년 {b.month}월 {b.day}일{_time_kor(et)}")
    if fmt == "F6":
        return f"공고일 ~ {dot_full(ed)}{_time_hm(et)}"
    raise ValueError(f"알 수 없는 날짜 형식: {fmt}")


_TOKEN = re.compile(r"\{d:(\d{4}-\d{2}-\d{2})\}")


def expand_tokens(text: str) -> str:
    return _TOKEN.sub(lambda m: dot_full(m.group(1)), text)


# ───────────────────────── 본문 HTML ─────────────────────────
def _ref_attachment(n: dict, kind: str) -> str:
    """kind('eligibility'|'documents') 정보가 담긴 첨부파일 이름."""
    holders = [a for a in n["attachments"] if kind in a.get("contains", [])]
    if len(holders) != 1:
        raise ValueError(f"{n['id']}: '{kind}' 정보를 담은 첨부가 정확히 1개여야 함 (현재 {len(holders)}개)")
    return holders[0]["filename"]


def _section_items(n: dict) -> list[tuple[str, list[str] | str]]:
    e = esc = html.escape
    items: list[tuple[str, list[str] | str]] = []
    items.append(("신청 기간", esc(format_period(n["period"]))))
    if n["eligibility_in"] == "body":
        items.append(("지원 대상", [esc(x) for x in n["eligibility"]]))
    else:
        items.append(("지원 대상", f"첨부파일 「{e(_ref_attachment(n, 'eligibility'))}」 내용을 확인하시기 바랍니다."))
    if n.get("capacity"):
        items.append(("모집 인원", esc(n["capacity"])))
    if n["documents_in"] == "attachment":
        items.append(("제출 서류", f"첨부파일 「{e(_ref_attachment(n, 'documents'))}」 내용을 확인하시기 바랍니다."))
    elif n["documents"]:
        items.append(("제출 서류", [esc(x) for x in n["documents"]]))
    else:
        items.append(("제출 서류", "별도 제출 서류 없음"))
    items.append(("신청 방법", esc(n["method"])))
    if n.get("notes"):
        items.append(("유의 사항", [esc(expand_tokens(x)) for x in n["notes"]]))
    c = n["contact"]
    items.append(("문의", esc(f"{c['dept']} (전화 {c['phone']}, 이메일 {c['email']})")))
    return items


def render_body(n: dict) -> str:
    """짝수 id는 소제목(h3) 형식, 홀수 id는 '■' 문단 형식으로 만들어 구조를 다양하게 한다."""
    parts = [f"<p>{html.escape(n['intro'])}</p>"]
    for title, value in _section_items(n):
        if n["id"] % 2 == 0:
            parts.append(f"<h3>{title}</h3>")
            if isinstance(value, list):
                parts.append("<ul>" + "".join(f"<li>{v}</li>" for v in value) + "</ul>")
            else:
                parts.append(f"<p>{value}</p>")
        else:
            if isinstance(value, list):
                parts.append(f"<p>■ {title}<br>" + "<br>".join(f"&nbsp;- {v}" for v in value) + "</p>")
            else:
                parts.append(f"<p>■ {title} : {value}</p>")
    return "\n".join(parts)


def public_notice(n: dict) -> dict:
    """가상 서버에 공개되는 필드만 담는다(정답 필드 없음)."""
    return {
        "id": n["id"],
        "category": n["category"],
        "title": n["title"],
        "department": n["department"],
        "posted_at": n["posted_at"],
        "views": n["views"],
        "body_html": render_body(n),
        "attachments": [{"filename": a["filename"], "type": a["type"]} for a in n["attachments"]],
    }


# ───────────────────────── 정답(truth) ─────────────────────────
def _dt(pair):
    """날짜와 시각을 분리 보존한다. 시각이 있으면 Asia/Seoul 기준 ISO 8601 일시도 함께 둔다."""
    d, t = pair
    return {"date": d, "time": t, "datetime": f"{d}T{t}:00{KST_OFFSET}" if t else None}


def truth_of(n: dict, eligibility: dict | None = None) -> dict:
    elig = (eligibility or ELIGIBILITY)[n["id"]]
    p = n["period"]
    rolling = p["type"] == "rolling"
    return {
        "id": n["id"],
        "category": n["category"],
        "title": n["title"],
        "posted_at": n["posted_at"],
        "apply_type": p["type"],
        "apply_start": None if rolling else _dt(p["start"]),
        "apply_end": None if rolling else _dt(p["end"]),
        "rolling_text": p["text"] if rolling else None,
        "date_format": None if rolling else p["fmt"],
        "eligibility": n["eligibility"],
        "eligibility_in": n["eligibility_in"],
        "required_documents": n["documents"],
        "documents_in": n["documents_in"],
        "capacity": n.get("capacity"),
        "attachments": [{"filename": a["filename"], "type": a["type"], "contains": a.get("contains", []),
                         "corrupt": bool(a.get("corrupt"))} for a in n["attachments"]],
        "conditions": elig[0],
        "persona_verdicts": {"cs_ai_3rd": {"verdict": elig[1], "reason": elig[2]}},
    }


# ───────────────────────── 시나리오 ─────────────────────────
def apply_modification(n: dict, mod: dict) -> dict:
    m = copy.deepcopy(n)
    for k, v in mod.items():
        if k == "day2_files":  # 첨부 생성기만 쓰는 표시(공개 데이터에 넣지 않음)
            continue
        if k == "notes_prepend":
            m["notes"] = list(v) + list(m.get("notes", []))
        else:
            m[k] = v
    return m


def build() -> dict:
    by_id = {n["id"]: n for n in NOTICES}
    modified = [apply_modification(by_id[i], mod) for i, mod in SCENARIO_UPDATED["modified"].items()]
    added = SCENARIO_UPDATED["added"]

    notices_json = [public_notice(n) for n in sorted(NOTICES, key=lambda x: x["id"])]
    scenario_json = {
        "modified": [public_notice(n) for n in modified],
        "added": [public_notice(n) for n in added],
        "hidden": list(SCENARIO_UPDATED["hidden"]),
    }
    corrupted = [{"notice_id": n["id"], "filename": a["filename"], "contains": a.get("contains", [])}
                 for n in NOTICES for a in n["attachments"] if a.get("corrupt")]
    truth_json = {
        "_note": "평가 전용 정답 데이터. 가상 서버·크롤러·서비스 DB·AI Agent에서 읽지 않는다.",
        "reference_date_default": REFERENCE_DATE_DEFAULT,
        "timezone": TIMEZONE,
        "personas": PERSONAS,
        "notices": [truth_of(n) for n in sorted(NOTICES, key=lambda x: x["id"])],
        "corrupted_attachments": corrupted,
        "scenarios": {
            "updated": {
                "modified": [truth_of(n) for n in modified],
                "added": [truth_of(n) for n in added],
                "hidden": list(SCENARIO_UPDATED["hidden"]),
            }
        },
    }

    _write(SITE_DATA / "notices.json", notices_json)
    _write(SITE_DATA / "scenarios" / "updated.json", scenario_json)
    _write(TRUTH_DIR / "mock_notices_truth.json", truth_json)
    day2 = build_day2(by_id)
    return {"notices": len(notices_json), "modified": len(modified), "added": len(added), "day2": day2}


def day2_notices(by_id: dict) -> tuple[list[dict], list[dict]]:
    modified = [apply_modification(by_id[i], mod) for i, mod in SCENARIO_DAY2["modified"].items()]
    return modified, SCENARIO_DAY2["added"]


def build_day2(by_id: dict) -> dict:
    modified, added = day2_notices(by_id)
    elig = {**ELIGIBILITY, **ELIGIBILITY_DAY2}
    _write(SITE_DATA / "scenarios" / "day2.json", {
        "modified": [public_notice(n) for n in modified],
        "added": [public_notice(n) for n in added],
        "hidden": list(SCENARIO_DAY2["hidden"]),
        "attachment_overrides": {str(i): mod["day2_files"] for i, mod in SCENARIO_DAY2["modified"].items()
                                 if mod.get("day2_files")},
    })
    _write(TRUTH_DIR / "scenario_day2_truth.json", {
        "_note": "평가 전용 정답 데이터(day2 시연 시나리오). 가상 서버·크롤러·서비스 DB·AI Agent에서 읽지 않는다.",
        "base": "mock_notices_truth.json",
        "modified": [truth_of(n, elig) for n in modified],
        "added": [truth_of(n, elig) for n in added],
        "hidden": list(SCENARIO_DAY2["hidden"]),
        "expected_changes": {
            "1001": ["apply_period", "attachments"],
            "1006": ["eligibility", "required_documents"],
            "1004": [],
        },
        "expected_new": [n["id"] for n in added],
    })
    return {"modified": len(modified), "added": len(added)}


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    print(build())
