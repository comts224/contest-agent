"""실제 Gemini API 확인(기본 실행에서는 건너뜀). RUN_LIVE_GEMINI=1일 때만, 요청 1~2회.

    $env:RUN_LIVE_GEMINI="1"; .venv\\Scripts\\python -m pytest backend/tests/extractor/test_live_gemini.py
"""

import os
from datetime import date

import pytest

from backend import config
from backend.extractor.llm import client_from_settings
from backend.extractor.pipeline import extract_one
from backend.extractor.prompt import NoticeInput, build_prompt

pytestmark = [pytest.mark.live_gemini,
              pytest.mark.skipif(os.environ.get("RUN_LIVE_GEMINI") != "1", reason="RUN_LIVE_GEMINI=1일 때만 실행")]


def test_structured_output_roundtrip():
    settings = config.gemini_settings()
    assert settings.api_key, "GEMINI_API_KEY 필요"
    client = client_from_settings(settings)
    n = NoticeInput("[가상] 캠퍼스 사진 공모전",
                    "■ 신청 기간 : 2026. 12. 21.(월) ~ 2027. 1. 15.(금) 18:00\n■ 지원 대상 : 가상대학교 재학생\n"
                    "■ 제출 서류 : 사진 파일, 작품 설명서", date(2026, 12, 20), "공모전")
    out = extract_one(client, build_prompt(n), n.posted_at)
    assert out.failure is None, out.failure
    v = out.validated
    assert v.apply_end_date == date(2027, 1, 15) and v.apply_end_time is not None
    assert v.required_documents and v.field_status["required_documents"]["status"] == "confirmed"
    assert client.budget.used_run <= 2
