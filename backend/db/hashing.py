"""해시와 '오래된 분석' 판단.

- notice_content_hash: 공지 제목·본문(개인정보 제거 후)의 SHA-256.
- sha256_file: 첨부파일 내용의 SHA-256(이름·URL이 같아도 내용 변경 감지).
- analysis_input: 분석에 들어간 입력의 스냅샷. 첨부는 (filename, source_url) 순으로 정렬해 순서를 고정하고
  다운로드 상태를 포함하므로, 내용 변경·다운로드 실패·첨부 추가/삭제가 모두 해시를 바꾼다.
  버전 2부터 파싱 상태와 추출 텍스트의 해시도 포함한다. 다시 파싱해 텍스트가 실제로 바뀌었을 때만
  오래된 분석이 되고, 파서 버전만 올라가고 텍스트가 같으면 그대로 최신이다.
- diff_analysis_input: 두 스냅샷의 차이를 사유별로 알려준다.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Iterable

SNAPSHOT_VERSION = 2


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path, chunk: int = 1 << 16) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def notice_content_hash(title: str, body_html: str) -> str:
    """줄바꿈·앞뒤 공백 차이는 무시한다."""
    norm = "\n".join(line.strip() for line in f"{title}\n{body_html}".replace("\r\n", "\n").split("\n"))
    return sha256_bytes(norm.strip().encode("utf-8"))


def text_hash(text: str | None) -> str | None:
    return sha256_bytes(text.encode("utf-8")) if text is not None else None


def attachment_entry(filename: str, source_url: str, download_status: str, sha256: str | None,
                     parse_status: str = "pending", text_sha256: str | None = None) -> dict[str, Any]:
    ok = download_status == "ok"
    return {"filename": filename, "source_url": source_url, "download_status": download_status,
            "sha256": sha256 if ok else None, "parse_status": parse_status if ok else "pending",
            "text_sha256": text_sha256 if ok else None}


def analysis_input(notice_content_hash_: str, attachments: Iterable[dict[str, Any]]) -> dict[str, Any]:
    items = sorted((attachment_entry(a["filename"], a["source_url"], a["download_status"], a.get("sha256"),
                                     a.get("parse_status", "pending"), a.get("text_sha256"))
                    for a in attachments), key=lambda a: (a["filename"], a["source_url"]))
    keys = [(a["filename"], a["source_url"]) for a in items]
    if len(keys) != len(set(keys)):
        raise ValueError("같은 (filename, source_url) 첨부가 중복됨")
    return {"version": SNAPSHOT_VERSION, "notice_content_hash": notice_content_hash_, "attachments": items}


def analysis_input_hash(snapshot: dict[str, Any]) -> str:
    canonical = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256_bytes(canonical.encode("utf-8"))


def diff_analysis_input(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """빈 목록이면 동일(최신). 사유 예: notice_changed, attachment_added:파일명,
    attachment_removed:파일명, attachment_content_changed:파일명,
    attachment_download_status_changed:파일명:ok->failed,
    attachment_parse_status_changed:파일명:pending->ok, attachment_text_changed:파일명"""
    reasons: list[str] = []
    if old.get("version") != new.get("version"):
        reasons.append("snapshot_version_changed")
    if old.get("notice_content_hash") != new.get("notice_content_hash"):
        reasons.append("notice_changed")
    o = {(a["filename"], a["source_url"]): a for a in old.get("attachments", [])}
    n = {(a["filename"], a["source_url"]): a for a in new.get("attachments", [])}
    for key in sorted(n.keys() - o.keys()):
        reasons.append(f"attachment_added:{key[0]}")
    for key in sorted(o.keys() - n.keys()):
        reasons.append(f"attachment_removed:{key[0]}")
    for key in sorted(o.keys() & n.keys()):
        a, b = o[key], n[key]
        if a["download_status"] != b["download_status"]:
            reasons.append(f"attachment_download_status_changed:{key[0]}:{a['download_status']}->{b['download_status']}")
        elif a["sha256"] != b["sha256"]:
            reasons.append(f"attachment_content_changed:{key[0]}")
        elif a.get("parse_status") != b.get("parse_status"):
            reasons.append(f"attachment_parse_status_changed:{key[0]}:{a.get('parse_status')}->{b.get('parse_status')}")
        elif a.get("text_sha256") != b.get("text_sha256"):
            reasons.append(f"attachment_text_changed:{key[0]}")
    return reasons
