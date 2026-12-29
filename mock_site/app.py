"""가상 공지 샌드박스 서버 (개발·테스트 전용).

실행: .venv\\Scripts\\python -m uvicorn mock_site.app:app --port 8100 --reload
환경 변수: MOCK_SCENARIO=base|updated|day2, MOCK_CRAWL_DELAY=초(기본 1), MOCK_DATA_DIR=(선택)
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from mock_site.data_store import CATEGORIES, NoticeStore

BASE_DIR = Path(__file__).resolve().parent
MEDIA_TYPES = {"pdf": "application/pdf", "hwpx": "application/hwp+zip", "hwp": "application/x-hwp"}
def robots_txt(crawl_delay: str | None = None) -> str:
    """MOCK_CRAWL_DELAY(초, 기본 1)를 robots.txt의 Crawl-delay로 알린다. 테스트용 서버만 0으로 띄운다."""
    raw = crawl_delay if crawl_delay is not None else os.environ.get("MOCK_CRAWL_DELAY", "1")
    delay = float(raw)
    if delay < 0:
        raise ValueError("MOCK_CRAWL_DELAY는 0 이상이어야 합니다.")
    return f"User-agent: *\nAllow: /\nDisallow: /admin\nCrawl-delay: {delay:g}\n"


def create_app(store: NoticeStore | None = None) -> FastAPI:
    store = store or NoticeStore.from_env()
    robots_body = robots_txt()
    app = FastAPI(title="가상 공지 샌드박스", docs_url=None, redoc_url=None, openapi_url=None)
    templates = Jinja2Templates(directory=BASE_DIR / "templates")
    app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException):
        if exc.status_code == 404:
            return templates.TemplateResponse(request, "not_found.html", {}, status_code=404)
        return PlainTextResponse(str(exc.detail), status_code=exc.status_code)

    @app.get("/", include_in_schema=False)
    def index():
        return RedirectResponse("/notices")

    @app.get("/notices", response_class=HTMLResponse)
    def notice_list(request: Request,
                    category: str | None = Query(None),
                    q: str | None = Query(None, max_length=100),
                    page: int = Query(1, ge=1, le=1000)):
        category = category or None
        items, total, pages = store.search(category, q, page)

        def page_url(p: int) -> str:
            params = {k: v for k, v in (("category", category), ("q", q), ("page", p)) if v}
            return "/notices?" + urlencode(params)

        return templates.TemplateResponse(request, "list.html", {
            "items": items, "total": total, "page": page, "pages": pages,
            "category": category or "", "q": q or "", "categories": CATEGORIES,
            "page_url": page_url,
        })

    @app.get("/notices/{notice_id}", response_class=HTMLResponse)
    def notice_detail(request: Request, notice_id: int):
        n = store.get(notice_id)
        if n is None:
            raise HTTPException(404)
        return templates.TemplateResponse(request, "detail.html", {"n": n})

    @app.get("/files/{notice_id}/{filename}")
    def download(notice_id: int, filename: str):
        path = store.attachment_path(notice_id, filename)
        if path is None:
            raise HTTPException(404)
        media = MEDIA_TYPES.get(store.attachment_type(notice_id, filename), "application/octet-stream")
        return FileResponse(path, media_type=media, filename=filename)

    @app.get("/robots.txt", response_class=PlainTextResponse, include_in_schema=False)
    def robots():
        return robots_body

    @app.get("/health")
    def health():
        return {"status": "ok", "scenario": store.scenario, "listed": len(store.listed()), "mock": True}

    return app


app = create_app()
