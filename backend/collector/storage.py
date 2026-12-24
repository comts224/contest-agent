"""첨부파일 저장소: 내용(SHA-256) 기준 경로에 보관한다.

- 경로: {root}/attachments/{sha256}{확장자}. 같은 내용은 한 번만 저장하고, 내용이 바뀌면 새 파일이 생긴다.
- 이전 버전 파일은 지우지 않는다. 저장소(storage/)는 Git에 포함하지 않는다(.gitignore).
- DB에는 저장소 루트 기준 상대 경로(attachments/...)를 기록해 로컬·Docker 경로 차이에 영향받지 않게 한다.
- 다운로드 중 임시 파일은 {root}/attachments/.tmp/*.part 이며 실패 시 즉시, 남은 것은 실행 시작 시 정리한다.
"""

from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath

SHA_RE = re.compile(r"^[0-9a-f]{64}$")
KNOWN_EXT = {".pdf", ".hwpx", ".hwp", ".docx", ".xlsx", ".pptx", ".zip", ".txt"}


class AttachmentStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.dir = self.root / "attachments"
        self.tmp_dir = self.dir / ".tmp"

    def cleanup_tmp(self) -> int:
        """이전 실행이 남긴 임시 파일(.part)만 지운다."""
        if not self.tmp_dir.is_dir():
            return 0
        n = 0
        for p in self.tmp_dir.glob("*.part"):
            p.unlink(missing_ok=True)
            n += 1
        return n

    @staticmethod
    def extension(filename: str) -> str:
        ext = PurePosixPath(filename).suffix.lower()
        return ext if ext in KNOWN_EXT else ".bin"

    def finalize(self, tmp_path: Path, sha256: str, filename: str) -> str:
        """임시 파일을 내용 기준 경로로 옮기고 상대 경로를 돌려준다. 이미 있으면 임시 파일만 지운다."""
        if not SHA_RE.match(sha256):
            raise ValueError("sha256 형식 오류")
        self.dir.mkdir(parents=True, exist_ok=True)
        final = self.dir / f"{sha256}{self.extension(filename)}"
        if final.exists():
            Path(tmp_path).unlink(missing_ok=True)
        else:
            os.replace(tmp_path, final)
        return final.relative_to(self.root).as_posix()

    def resolve(self, storage_path: str) -> Path:
        return self.root / storage_path
