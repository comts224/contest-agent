"""파서 공통 정의: 결과 구조, 제한값, 파서 버전."""

from __future__ import annotations

from dataclasses import dataclass, field

MB = 1024 * 1024

# 추출 규칙이 바뀌면 올린다. parser_version이 달라진 첨부는 --outdated로 다시 파싱할 수 있다.
RULES_VERSION = {"pdf": 1, "hwpx": 2, "unsupported": 1}


@dataclass(frozen=True)
class ParseLimits:
    max_file_bytes: int = 20 * MB
    max_pdf_pages: int = 200
    max_zip_entries: int = 200
    max_entry_bytes: int = 20 * MB           # HWPX 항목 1개 압축 해제 크기
    max_total_uncompressed: int = 100 * MB   # HWPX 전체 압축 해제 크기
    max_compression_ratio: float = 100.0
    max_text_chars: int = 1_000_000
    timeout_seconds: float = 30.0            # 파일 1개(별도 프로세스) 제한 시간


@dataclass
class ParseResult:
    """status: ok | partial | failed | unsupported. partial·failed·unsupported는 reasons가 반드시 있다.
    partial의 text는 불완전한 정보다(이후 Agent가 이것만으로 자격·서류를 확정하지 않는다)."""

    status: str
    text: str | None = None
    reasons: list[str] = field(default_factory=list)
    parser_version: str = ""

    def to_dict(self) -> dict:
        return {"status": self.status, "text": self.text, "reasons": list(self.reasons),
                "parser_version": self.parser_version}

    @classmethod
    def from_dict(cls, d: dict) -> "ParseResult":
        return cls(d["status"], d.get("text"), list(d.get("reasons", [])), d.get("parser_version", ""))


def parser_version(kind: str) -> str:
    if kind == "pdf":
        import pypdf

        return f"pdf:pypdf-{pypdf.__version__}/r{RULES_VERSION['pdf']}"
    if kind == "hwpx":
        return f"hwpx:r{RULES_VERSION['hwpx']}"
    return f"unsupported:r{RULES_VERSION['unsupported']}"


def finish_text(lines: list[str], limits: ParseLimits, reasons: list[str]) -> str:
    """줄 정리(앞뒤 공백 제거, 빈 줄 제거)와 길이 제한. 넘으면 자르고 reasons에 text_truncated를 남긴다."""
    flat = (ln.strip() for chunk in lines if chunk for ln in chunk.splitlines())
    text = "\n".join(ln for ln in flat if ln)
    if len(text) > limits.max_text_chars:
        text = text[: limits.max_text_chars]
        reasons.append(f"text_truncated:{limits.max_text_chars}")
    return text
