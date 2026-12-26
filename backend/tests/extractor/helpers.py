"""추출기 테스트 도우미: 가짜 LLM과 응답 생성기(실제 API 호출 없음)."""

from __future__ import annotations

import json
from typing import Any, Callable

from backend.extractor.llm import LLMResponse


def q(text: str, source: str = "body", quote: str | None = None) -> dict[str, str]:
    return {"text": text, "source": source, "quote": quote if quote is not None else text}


def dc(date: str | None, quote: str, source: str = "body", time: str | None = None,
       relative: str | None = None) -> dict[str, Any]:
    return {"date": date, "time": time, "relative": relative, "source": source, "quote": quote}


def extraction(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"summary": None, "apply_type": "unknown", "rolling": None,
                            "apply_start_candidates": [], "apply_end_candidates": [], "eligibility": [],
                            "conditions": [], "required_documents": [], "no_documents_required": None,
                            "apply_method": None, "capacity": None, "conflicts": [], "unverifiable": []}
    base.update(kw)
    return base


class FakeLLM:
    """응답을 차례로 돌려주는 가짜 클라이언트. 항목은 dict(JSON으로 변환)·str(그대로)·예외·함수."""

    def __init__(self, responses: list[Any] | Callable[[str, str], Any], model: str = "fake-model"):
        self.responses = responses
        self.model = model
        self.calls: list[tuple[str, str]] = []

    def generate(self, system: str, user: str, schema: type) -> LLMResponse:
        self.calls.append((system, user))
        item = self.responses(system, user) if callable(self.responses) else self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        text = json.dumps(item, ensure_ascii=False) if isinstance(item, dict) else item
        return LLMResponse(text=text, model=self.model, input_tokens=1000, output_tokens=300, finish_reason="STOP")
