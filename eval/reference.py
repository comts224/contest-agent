"""평가용 기준일과 모집 상태 계산.

모집 상태는 저장하지 않고 기준일(REFERENCE_DATE)로 계산한다.
기준일은 날짜 단위로 비교한다(마감일 당일은 '진행').
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

TRUTH_PATH = Path(__file__).resolve().parent / "truth" / "mock_notices_truth.json"
DEFAULT_REFERENCE_DATE = "2026-12-28"


def get_reference_date() -> date:
    return date.fromisoformat(os.environ.get("REFERENCE_DATE", DEFAULT_REFERENCE_DATE))


def status_of(item: dict, ref: date) -> str:
    """'예정' | '진행' | '마감' | '상시'"""
    if item["apply_type"] == "rolling":
        return "상시"
    start = date.fromisoformat(item["apply_start"]["date"])
    end = date.fromisoformat(item["apply_end"]["date"])
    if ref < start:
        return "예정"
    if ref > end:
        return "마감"
    return "진행"


def load_truth() -> dict:
    return json.loads(TRUTH_PATH.read_text(encoding="utf-8"))
