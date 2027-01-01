"""가상 공지 데이터 로드·검증·검색.

원본은 data/notices.json(+ 시나리오 파일)이며 DB를 사용하지 않는다.
이 모듈은 공개 데이터만 다룬다. 평가용 정답 데이터는 읽지 않는다.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date
from html import unescape
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

DATA_DIR = Path(__file__).resolve().parent / "data"
CATEGORIES = ["공모전", "장학", "비교과", "취업", "교육"]
SCENARIOS = ("base", "updated", "day2")
PER_PAGE = 10

Category = Literal["공모전", "장학", "비교과", "취업", "교육"]


class Attachment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    filename: str
    type: Literal["pdf", "hwpx", "hwp"]

    @field_validator("filename")
    @classmethod
    def _safe_name(cls, v: str) -> str:
        if not v or "/" in v or "\\" in v or ".." in v or v.startswith("."):
            raise ValueError(f"안전하지 않은 첨부파일 이름: {v!r}")
        return v


class Notice(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    category: Category
    title: str
    department: str
    posted_at: date
    views: int
    body_html: str
    attachments: list[Attachment]

    @property
    def body_text(self) -> str:
        return unescape(re.sub(r"<[^>]+>", " ", self.body_html))


class NoticeStore:
    def __init__(self, data_dir: Path = DATA_DIR, scenario: str = "base"):
        if scenario not in SCENARIOS:
            raise ValueError(f"알 수 없는 시나리오: {scenario!r} (가능: {', '.join(SCENARIOS)})")
        self.data_dir = Path(data_dir)
        self.files_dir = (self.data_dir / "files").resolve()
        self.scenario = scenario
        self._by_id: dict[int, Notice] = {}
        self._hidden: set[int] = set()
        self._file_overrides: dict[int, set[str]] = {}  # day2: 시나리오 폴더에 있는 바뀐 첨부
        self._load()

    @classmethod
    def from_env(cls) -> "NoticeStore":
        data_dir = Path(os.environ.get("MOCK_DATA_DIR", DATA_DIR))
        return cls(data_dir, os.environ.get("MOCK_SCENARIO", "base"))

    def _read(self, rel: str):
        return json.loads((self.data_dir / rel).read_text(encoding="utf-8"))

    def _load(self) -> None:
        for raw in self._read("notices.json"):
            n = Notice.model_validate(raw)
            if n.id in self._by_id:
                raise ValueError(f"중복된 공지 ID: {n.id}")
            self._by_id[n.id] = n
        if self.scenario in ("updated", "day2"):
            sc = self._read(f"scenarios/{self.scenario}.json")
            for raw in sc["modified"]:
                n = Notice.model_validate(raw)
                if n.id not in self._by_id:
                    raise ValueError(f"수정 대상 공지가 없음: {n.id}")
                self._by_id[n.id] = n
            for raw in sc["added"]:
                n = Notice.model_validate(raw)
                if n.id in self._by_id:
                    raise ValueError(f"추가 공지 ID 중복: {n.id}")
                self._by_id[n.id] = n
            # 목록에서만 사라진다(상세 페이지는 유지). 삭제를 의미하지 않는다.
            self._hidden = set(sc["hidden"])
            self._file_overrides = {int(k): set(v) for k, v in sc.get("attachment_overrides", {}).items()}

    # ───────── 조회 ─────────
    def listed(self) -> list[Notice]:
        items = [n for n in self._by_id.values() if n.id not in self._hidden]
        return sorted(items, key=lambda n: (n.posted_at, n.id), reverse=True)

    def get(self, notice_id: int) -> Notice | None:
        return self._by_id.get(notice_id)

    def search(self, category: str | None = None, q: str | None = None,
               page: int = 1, per_page: int = PER_PAGE) -> tuple[list[Notice], int, int]:
        """(해당 페이지 공지, 전체 건수, 전체 페이지 수)"""
        items = self.listed()
        if category:
            items = [n for n in items if n.category == category]
        if q and q.strip():
            needle = q.strip().casefold()
            items = [n for n in items if needle in n.title.casefold() or needle in n.body_text.casefold()]
        total = len(items)
        pages = max(1, -(-total // per_page))
        start = (page - 1) * per_page
        return items[start:start + per_page], total, pages

    def attachment_path(self, notice_id: int, filename: str) -> Path | None:
        """공지에 등록된 첨부만 허용하고, files 폴더 밖 경로는 거부한다."""
        n = self.get(notice_id)
        if n is None or filename not in {a.filename for a in n.attachments}:
            return None
        base = self.files_dir
        if filename in self._file_overrides.get(notice_id, ()):
            base = (self.data_dir / "scenarios" / f"{self.scenario}_files").resolve()
        path = (base / str(notice_id) / filename).resolve()
        if base not in path.parents or not path.is_file():
            return None
        return path

    def attachment_type(self, notice_id: int, filename: str) -> str | None:
        n = self.get(notice_id)
        if n is None:
            return None
        return next((a.type for a in n.attachments if a.filename == filename), None)
