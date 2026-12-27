"""공용 LLM 클라이언트의 대화형(Function Calling) 호출 테스트(실제 API 호출 없음)."""

import json
from types import SimpleNamespace

import pytest
from google.genai import errors as genai_errors

from backend.llm.client import (BudgetExceeded, CallBudget, ChatResponse, FunctionCall, GeminiClient,
                                TransientError)


def err(code):
    return genai_errors.APIError(code, {"error": {"code": code, "message": "x", "status": "", "details": []}})


def ok(*calls):
    return ChatResponse(calls=list(calls), text=None, model="m", input_tokens=5, output_tokens=2, finish_reason="STOP")


def make(send_chat, tmp_path, per_run=40, total=80, clock=None):
    budget = CallBudget(per_run, total, tmp_path / "agent_calls.jsonl")
    kw = {"clock": clock} if clock else {}
    return GeminiClient(api_key="k", model="m", min_interval=0, budget=budget, send_chat=send_chat,
                        sleep=lambda s: None, **kw)


def test_chat_retries_transient_and_counts_every_attempt(tmp_path):
    items = [err(503), ok(FunctionCall("search_notices", {}, "1"))]

    def send(system, history, tools, allowed):
        x = items.pop(0)
        if isinstance(x, Exception):
            raise x
        return x
    c = make(send, tmp_path)
    r = c.chat("s", [{"role": "user", "text": "q"}], [])
    assert r.calls[0].name == "search_notices"
    lines = [json.loads(x) for x in (tmp_path / "agent_calls.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [x["type"] for x in lines].count("request") == 2


def test_chat_respects_turn_deadline_and_budget(tmp_path):
    now = {"t": 0.0}
    c = make(lambda *a: (_ for _ in ()).throw(err(503)), tmp_path, clock=lambda: now["t"])
    with pytest.raises(TransientError, match="deadline"):
        c.chat("s", [], [], deadline=1.0)  # 재시도 대기가 기한을 넘기면 재시도하지 않음
    c2 = make(lambda *a: ok(), tmp_path, per_run=1)
    c2.chat("s", [], [])
    with pytest.raises(BudgetExceeded):
        c2.chat("s", [], [])


def test_sdk_chat_builds_tools_config_and_parses_calls(tmp_path):
    captured = {}

    class Models:
        def generate_content(self, model, contents, config):
            captured.update(model=model, contents=contents, config=config)
            part = SimpleNamespace(function_call=SimpleNamespace(name="get_notice_detail", args={"notice_id": "x"},
                                                                  id="id1"), text=None, thought=None)
            cand = SimpleNamespace(finish_reason=SimpleNamespace(name="STOP"), content=SimpleNamespace(parts=[part]))
            usage = SimpleNamespace(prompt_token_count=10, candidates_token_count=3, thoughts_token_count=0)
            return SimpleNamespace(candidates=[cand], usage_metadata=usage)

    c = GeminiClient(api_key="k", model="m", min_interval=0, budget=CallBudget(40, 80, tmp_path / "a.jsonl"),
                     sleep=lambda s: None)
    c._client = lambda: SimpleNamespace(models=Models())  # 실제 SDK 클라이언트 대신
    history = [{"role": "user", "text": "질문"},
               {"role": "model", "raw": None, "text": None,
                "calls": [{"name": "search_notices", "args": {"keywords": "AI"}, "id": "a"}]},
               {"role": "tool", "results": [{"id": "a", "name": "search_notices", "response": {"data": {}}}]}]
    tools = [{"name": "search_notices", "description": "d", "parameters": {"type": "object", "properties": {}}}]
    r = c.chat("sys", history, tools, allowed=["final_answer"])
    cfg = captured["config"]
    assert cfg.automatic_function_calling.disable is True and cfg.temperature == 0
    assert cfg.tool_config.function_calling_config.allowed_function_names == ["final_answer"]
    assert str(cfg.tool_config.function_calling_config.mode).endswith("ANY")
    assert cfg.tools[0].function_declarations[0].name == "search_notices"
    roles = [x.role for x in captured["contents"]]
    assert roles == ["user", "model", "user"]
    assert captured["contents"][2].parts[0].function_response.id == "a"
    assert r.calls == [FunctionCall("get_notice_detail", {"notice_id": "x"}, "id1")] and r.input_tokens == 10


def test_tests_cannot_reach_real_sdk(tmp_path):
    from backend.llm.client import PermanentError

    c = GeminiClient(api_key="k", model="m", min_interval=0, budget=CallBudget(40, 80, tmp_path / "a.jsonl"),
                     sleep=lambda s: None)
    with pytest.raises(PermanentError, match="AssertionError"):
        c.chat("s", [{"role": "user", "text": "q"}], [])
