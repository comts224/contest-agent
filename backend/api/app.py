"""서비스 API (FastAPI, 기본 127.0.0.1:8200).

    .venv\\Scripts\\python -m uvicorn backend.api.app:app --host 127.0.0.1 --port 8200

- Agent 로직·DB 스키마는 바꾸지 않고 감싸기만 한다. DB는 읽기 전용 세션만 쓴다.
- 세션 ID는 X-Session-Id 헤더로만 주고받는다(URL에 넣지 않음). 세션 ID·질문 내용·사용자 조건 값은 로그에 쓰지 않는다.
- 실제 Gemini 호출은 AGENT_LIVE=1일 때만(질문 API). 목록·상세 API는 Gemini를 부르지 않는다.
- 오류 응답 형식: {"error": {"code": "...", "message": "...", "details": [...]}} (details는 입력 오류일 때만)
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from contextlib import AbstractContextManager
from typing import Any

from fastapi import FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from sqlalchemy import literal, select
from sqlalchemy.orm import Session

from backend import config
from backend.agent.answer import build_card
from backend.agent.attachments_info import attachment_list
from backend.agent.calendar import calendar_info, to_ics
from backend.agent.updates import get_updates
from backend.agent.clock import STATUS_LABELS, ReferenceClock
from backend.agent.controller import Agent, agent_from_settings
from backend.agent.departments import MOCK_TABLE_NOTE
from backend.agent.profile import FIELD_LABELS, UserProfile
from backend.agent.tools import SearchArgs, ToolContext, resolve, search_notices
from backend.api.sessions import SessionLimitReached, SessionStore
from backend.db.models import CATEGORIES

log = logging.getLogger("contest_agent.api")

API_VERSION = "api-v1"
MAX_LIST_LIMIT = 50


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message


def _err(status: int, code: str, message: str, details: list[dict[str, Any]] | None = None) -> JSONResponse:
    body: dict[str, Any] = {"code": code, "message": message}
    if details:
        body["details"] = details
    return JSONResponse(status_code=status, content={"error": body})


def _details(errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # 입력값(input)은 돌려주지 않는다(사용자 조건 값이 응답·로그에 다시 나오지 않게)
    return [{"loc": ".".join(str(x) for x in e.get("loc", ())), "msg": e.get("msg", "")} for e in errors][:10]


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=4000)
    profile_form: UserProfile | None = None  # 화면 입력 폼(사용자가 직접 입력한 값)


def create_app(*, api: config.ApiSettings | None = None, agent_settings: config.AgentSettings | None = None,
               enabled_sources: list[str] | None = None,
               session_provider: Callable[[], AbstractContextManager[Session]] | None = None,
               agent_factory: Callable[[], Agent] | None = None,
               store: SessionStore | None = None) -> FastAPI:
    api = api or config.api_settings()
    ast = agent_settings or config.agent_settings()
    sources = enabled_sources if enabled_sources is not None else config.enabled_sources()
    if session_provider is None:
        from backend.db.session import readonly_session as session_provider  # 읽기 전용
    clock = ReferenceClock.from_settings(ast)
    if store is None:  # SessionStore는 __len__이 있어 비어 있으면 거짓이므로 or를 쓰지 않는다
        store = SessionStore(api.session_ttl, api.max_sessions)
    chat_slots = threading.BoundedSemaphore(api.max_concurrent_chats)
    agent_lock = threading.Lock()
    agent_box: dict[str, Agent] = {}

    def get_agent() -> Agent:
        with agent_lock:
            if "a" not in agent_box:
                agent_box["a"] = agent_factory() if agent_factory else agent_from_settings(ast, sources)
            return agent_box["a"]

    app = FastAPI(title="교내 공지 AI Agent 서비스 API", version=API_VERSION, docs_url="/api/docs",
                  openapi_url="/api/openapi.json", redoc_url=None)
    app.state.store = store
    app.add_middleware(CORSMiddleware, allow_origins=list(api.cors_origins), allow_credentials=False,
                       allow_methods=["GET", "POST", "PUT", "DELETE"], allow_headers=["Content-Type", "X-Session-Id"])

    @app.middleware("http")
    async def _log(request: Request, call_next):  # 메서드·경로·상태·시간만 기록(헤더·본문·세션 ID 없음)
        t0 = time.monotonic()
        resp = await call_next(request)
        log.info("%s %s %s %dms", request.method, request.url.path, resp.status_code,
                 int((time.monotonic() - t0) * 1000))
        return resp

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, e: ApiError):
        return _err(e.status, e.code, e.message)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, e: StarletteHTTPException):  # 본문 해석 실패·없는 경로 등도 같은 오류 형식으로
        code, msg = {400: ("invalid_json", "요청 본문을 읽을 수 없습니다(UTF-8 JSON인지 확인하세요)."),
                     404: ("not_found", "없는 경로입니다."),
                     405: ("method_not_allowed", "허용되지 않는 메서드입니다.")}.get(
            e.status_code, ("http_error", "요청을 처리할 수 없습니다."))
        return _err(e.status_code, code, msg)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, e: RequestValidationError):
        return _err(422, "invalid_request", "입력값이 올바르지 않습니다.", _details(e.errors()))

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, e: Exception):
        log.error("unhandled error: %s", type(e).__name__)
        return _err(500, "internal_error", "서버 내부 오류가 발생했습니다.")

    def entry_of(sid: str | None, required: bool = True):
        if not sid:
            if required:
                raise ApiError(400, "session_required", "X-Session-Id 헤더가 필요합니다. POST /api/sessions로 세션을 만드세요.")
            return None
        e = store.get(sid)
        if e is None:
            raise ApiError(404, "session_not_found", "세션이 없거나 만료되었습니다. 새 세션을 만드세요.")
        return e

    def ctx_for(db: Session, profile: UserProfile) -> ToolContext:
        return ToolContext(session=db, enabled_sources=sources, clock=clock, school_names=ast.school_names,
                           profile=profile, user_texts=[])

    # ── 상태·메타 ────────────────────────────────────────────────────────
    @app.get("/api/health")
    def health() -> dict[str, Any]:
        db_ok = True
        try:
            with session_provider() as db:
                db.scalar(select(literal(1)))
        except Exception:  # noqa: BLE001 - 연결 실패는 상태로만 알린다
            db_ok = False
        from backend.llm.client import CallBudget
        used = CallBudget(ast.max_calls_per_run, ast.call_budget, ast.usage_log).used_total
        return {"status": "ok" if db_ok else "degraded", "api_version": API_VERSION, "db": "ok" if db_ok else "error",
                "reference": clock.describe(), "enabled_sources": sources,
                "agent": {"live": api.agent_live, "model": ast.model, "api_key_configured": bool(ast.api_key),
                          "call_budget": {"used_total": used, "total": ast.call_budget}},
                "sessions": {"active": len(store), "max": api.max_sessions, "ttl_seconds": int(api.session_ttl)}}

    @app.get("/api/meta")
    def meta() -> dict[str, Any]:
        return {"categories": list(CATEGORIES),
                "statuses": [{"code": k, "label": v} for k, v in STATUS_LABELS.items()],
                "default_statuses": ["open", "rolling", "unknown_period"],
                "profile_fields": [{"name": k, "label": v} for k, v in FIELD_LABELS.items()],
                "profile_options": {"enrollment": ["재학", "휴학", "졸업"], "degree": ["학부", "대학원"],
                                    "year": {"min": 1, "max": 6}, "gpa": {"min": 0, "max": 4.5},
                                    "graduation": "YYYY-MM"},
                "school_names": list(ast.school_names), "department_table_note": MOCK_TABLE_NOTE,
                "limits": {"message_max_chars": api.max_message_chars, "list_max_limit": MAX_LIST_LIMIT,
                           "recommendations_max": 10},
                "reference": clock.describe()}

    # ── 세션 ─────────────────────────────────────────────────────────────
    @app.post("/api/sessions", status_code=201)
    def create_session() -> dict[str, Any]:
        try:
            sid = store.create()
        except SessionLimitReached:
            raise ApiError(503, "session_limit", "동시에 사용할 수 있는 세션 수를 넘었습니다. 잠시 후 다시 시도하세요.") from None
        return {"session_id": sid, "ttl_seconds": int(api.session_ttl)}

    @app.delete("/api/sessions", status_code=204)
    def delete_session(x_session_id: str | None = Header(default=None)) -> Response:
        entry_of(x_session_id)
        store.remove(x_session_id)
        return Response(status_code=204)

    @app.get("/api/sessions/profile")
    def get_profile(x_session_id: str | None = Header(default=None)) -> dict[str, Any]:
        e = entry_of(x_session_id)
        p = e.session.profile
        return {"profile": p.model_dump(mode="json", exclude_none=True, exclude_defaults=True),
                "provided_fields": p.provided()}

    @app.put("/api/sessions/profile")
    def put_profile(body: UserProfile, x_session_id: str | None = Header(default=None)) -> dict[str, Any]:
        e = entry_of(x_session_id)
        if not e.lock.acquire(blocking=False):
            raise ApiError(409, "session_busy", "이 세션의 질문을 처리하는 중입니다. 끝난 뒤 다시 시도하세요.")
        try:
            e.session.profile = body  # 화면 폼 값으로 통째로 바꾼다(빈 객체면 조건 삭제)
        finally:
            e.lock.release()
        return {"profile": body.model_dump(mode="json", exclude_none=True, exclude_defaults=True),
                "provided_fields": body.provided()}

    # ── 질문(Agent) ──────────────────────────────────────────────────────
    @app.post("/api/chat")
    def chat(body: ChatRequest, x_session_id: str | None = Header(default=None)) -> dict[str, Any]:
        if len(body.message) > api.max_message_chars:
            raise ApiError(422, "message_too_long", f"질문은 {api.max_message_chars}자 이내로 입력하세요.")
        e = entry_of(x_session_id)
        if not api.agent_live:
            raise ApiError(503, "agent_live_disabled",
                           "실제 AI 호출이 꺼져 있습니다(AGENT_LIVE=1일 때만 질문을 처리합니다). 목록·상세 API는 사용할 수 있습니다.")
        if not chat_slots.acquire(blocking=False):
            raise ApiError(429, "too_many_requests", "다른 질문을 처리하는 중입니다. 잠시 후 다시 시도하세요.")
        try:
            if not e.lock.acquire(blocking=False):
                raise ApiError(409, "session_busy", "이 세션의 이전 질문을 처리하는 중입니다.")
            try:
                form = body.profile_form.model_dump(exclude_none=True, exclude_defaults=True) if body.profile_form else None
                result = get_agent().run(e.session, body.message, profile_form=form or None)
            finally:
                store.touch(e)
                e.lock.release()
        finally:
            chat_slots.release()
        if result.status == "llm_error":
            kinds = {t.get("status") for t in result.trace if t.get("type") == "llm"}
            if "error:quota_exhausted" in kinds:
                raise ApiError(503, "quota_exhausted", "AI API의 하루 사용량이 소진되었습니다. 내일 다시 시도하세요.")
            if "error:budget_exceeded" in kinds:
                raise ApiError(503, "call_budget_exceeded", "설정된 AI 호출 상한에 도달했습니다.")
        return {"api_version": API_VERSION, **result.to_dict()}

    # ── 공지 목록·상세(Gemini 호출 없음) ─────────────────────────────────
    @app.get("/api/notices")
    def list_notices(keywords: str | None = None, categories: list[str] | None = Query(default=None),
                     status: list[str] | None = Query(default=None), deadline_from: str | None = None,
                     deadline_to: str | None = None, open_from: str | None = None, open_to: str | None = None,
                     exclude_ineligible: bool = False, limit: int = Query(default=20, ge=1, le=MAX_LIST_LIMIT),
                     x_session_id: str | None = Header(default=None)) -> dict[str, Any]:
        e = entry_of(x_session_id, required=False)
        raw = {k: v for k, v in {"keywords": keywords, "categories": categories, "status": status,
                                 "deadline_from": deadline_from, "deadline_to": deadline_to, "open_from": open_from,
                                 "open_to": open_to, "exclude_ineligible": exclude_ineligible}.items() if v is not None}
        try:
            args = SearchArgs.model_validate(raw)  # Agent 검색 도구와 같은 검증
        except ValidationError as ex:
            return _err(422, "invalid_request", "입력값이 올바르지 않습니다.", _details(ex.errors()))
        args = args.model_copy(update={"limit": limit})  # 화면 목록은 최대 50건
        profile = e.session.profile if e else UserProfile()
        with session_provider() as db:
            return search_notices(ctx_for(db, profile), args)

    @app.get("/api/updates")
    def updates(after: int | None = Query(default=None, ge=0), days: int = Query(default=7, ge=1, le=30),
                deadline_within_days: int = Query(default=3, ge=0, le=14),
                categories: list[str] | None = Query(default=None), keywords: str | None = Query(default=None, max_length=50),
                hide_ineligible: bool = False, limit: int = Query(default=20, ge=1, le=MAX_LIST_LIMIT),
                x_session_id: str | None = Header(default=None)) -> dict[str, Any]:
        e = entry_of(x_session_id, required=False)
        bad = [c for c in categories or [] if c not in CATEGORIES]
        if bad or len(categories or []) > 6:
            return _err(422, "invalid_request", "입력값이 올바르지 않습니다.",
                        [{"loc": "query.categories", "msg": "허용되지 않는 분류"}])
        profile = e.session.profile if e else UserProfile()
        with session_provider() as db:
            body = get_updates(ctx_for(db, profile), real_now=datetime.now(timezone.utc), after=after, days=days,
                               deadline_within_days=deadline_within_days, categories=categories, keywords=keywords,
                               hide_ineligible=hide_ineligible, limit=limit)
        return {"api_version": API_VERSION, "reference": clock.describe(), **body}

    def check_id(notice_id: str) -> None:
        if len(notice_id) > 40 or not all(c.isalnum() or c in "_:-" for c in notice_id):
            raise ApiError(422, "invalid_request", "notice_id 형식이 올바르지 않습니다.")

    def view_of(db: Session, notice_id: str):
        v = resolve(db, sources, notice_id)
        if v is None:
            raise ApiError(404, "notice_not_found", "해당 공지가 없습니다.")
        return v

    @app.get("/api/notices/{notice_id}")
    def notice(notice_id: str, x_session_id: str | None = Header(default=None)) -> dict[str, Any]:
        e = entry_of(x_session_id, required=False)
        check_id(notice_id)
        profile = e.session.profile if e else UserProfile()
        with session_provider() as db:
            v = view_of(db, notice_id)
            ctx = ctx_for(db, profile)
            return {"reference": clock.describe(), "card": build_card(ctx, v, None)}

    @app.get("/api/notices/{notice_id}/attachments")
    def notice_attachments(notice_id: str) -> dict[str, Any]:
        check_id(notice_id)
        with session_provider() as db:
            return attachment_list(view_of(db, notice_id))

    @app.get("/api/notices/{notice_id}/calendar")
    def notice_calendar(notice_id: str) -> dict[str, Any]:
        check_id(notice_id)
        with session_provider() as db:
            return calendar_info(view_of(db, notice_id), clock.now())

    @app.get("/api/notices/{notice_id}/calendar.ics")
    def notice_calendar_ics(notice_id: str) -> Response:
        check_id(notice_id)
        with session_provider() as db:
            info = calendar_info(view_of(db, notice_id), clock.now())
        if not info["available"]:
            return _err(409, "calendar_unavailable", info["reason"] or "캘린더 일정을 만들 수 없습니다.",
                        [{"loc": "notice_id", "msg": info["reason_code"]}])
        fname = info["notice_id"].replace(":", "-") + "-deadline.ics"
        return Response(content=to_ics(info, datetime.now(timezone.utc)).encode("utf-8"),
                        media_type="text/calendar; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{fname}"',
                                 "X-Content-Type-Options": "nosniff"})

    return app


def __getattr__(name: str) -> Any:  # uvicorn backend.api.app:app 실행 시에만 설정을 읽어 앱을 만든다
    if name == "app":
        globals()["app"] = create_app()
        return globals()["app"]
    raise AttributeError(name)
