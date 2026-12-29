"""FastAPI app factory for the avakit core host (API + WebSocket + static UI hook).

The core app exposes the engine/job/artifact/model/upload/settings/pipeline API and the
`/ws` and `/ws/mic` WebSockets. Interface-specific routers (e.g. license notices) are passed
in with `extra_routers`, and a built SPA can be served by passing `static_dir`.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .config import Settings
from .domain.errors import DomainError
from .domain.protocol import PROTOCOL_VERSION
from .presentation.errors import domain_error_handler
from .presentation.routers import (
    artifacts,
    engines,
    jobs,
    models,
    pipelines,
    settings as settings_router,
    uploads,
)
from .presentation.security import host_header_allowed, origin_allowed, token_valid
from .presentation.state import AppState
from .presentation.websocket import router as ws_router

log = logging.getLogger("avakit")

MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def create_app(
    settings: Settings | None = None,
    token: str | None = None,
    token_provided: bool = False,
    extra_routers: Iterable[APIRouter] = (),
    static_dir: str | Path | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    if not token_provided:
        from .presentation.security import new_token, token_from_env

        token = token_from_env() or (new_token() if settings.require_token else None)

    state = AppState(settings, token)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        state.engines.scan()
        state.start_background()
        try:
            yield
        finally:
            await state.stop_background()
            await state.shutdown()
            state.close()

    app = FastAPI(title="avakit", version=__version__, lifespan=lifespan)
    app.state.avakit = state

    @app.middleware("http")
    async def local_security(request: Request, call_next):
        # Host header check (DNS rebinding protection)
        if not host_header_allowed(request.headers.get("host"), settings.port):
            return JSONResponse(
                status_code=403, content={"code": "forbidden", "message": "invalid Host header"}
            )
        # Origin check for browser requests
        if not origin_allowed(request.headers.get("origin"), settings.port):
            return JSONResponse(
                status_code=403, content={"code": "forbidden", "message": "invalid Origin"}
            )
        # Token required for every /api request except /api/health (mission §6.1: no
        # management API stays open just because it is on localhost). Mutating requests and
        # all other API routes accept the token in `X-Avakit-Token` or `?token=` (needed by
        # <audio>/<img>/<a> URLs and WebSocket). Static UI files and /api/health stay open.
        path = request.url.path
        is_api = path == "/api" or path.startswith("/api/")
        needs_token = is_api and path != "/api/health"
        if (needs_token or request.method in MUTATING_METHODS) and not token_valid(
            state.token,
            request.headers.get("x-avakit-token") or request.query_params.get("token"),
        ):
            return JSONResponse(
                status_code=403,
                content={"code": "forbidden", "message": "missing or invalid X-Avakit-Token"},
            )
        return await call_next(request)

    app.add_exception_handler(DomainError, domain_error_handler)

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_request: Request, exc: RequestValidationError):
        # Stable `{code, message}` envelope instead of FastAPI's default 422 body; details
        # only list the offending field locations and messages.
        parts = []
        for err in exc.errors()[:5]:
            loc = ".".join(str(x) for x in err.get("loc", []) if x != "body")
            parts.append(f"{loc}: {err.get('msg', 'invalid')}")
        return JSONResponse(
            status_code=400,
            content={"code": "invalid_request", "message": "request validation failed: " + "; ".join(parts)},
        )
    app.include_router(engines.router)
    app.include_router(jobs.router)
    app.include_router(artifacts.router)
    app.include_router(models.router)
    app.include_router(uploads.router)
    app.include_router(settings_router.router)
    app.include_router(pipelines.router)
    for router in extra_routers:
        app.include_router(router)
    app.include_router(ws_router)

    @app.get("/api/health")
    async def health():
        return {
            "status": "ok",
            "protocol": PROTOCOL_VERSION,
            "engines": [d.id for d in state.engines.list()],
        }

    # Serve a built SPA when the embedding application provides `static_dir`.
    if static_dir is not None:
        web_dir = Path(static_dir).resolve()
        index_html = web_dir / "index.html"
    else:
        web_dir = None
        index_html = None
    if web_dir is not None and index_html is not None and index_html.is_file():
        assets = web_dir / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets)), name="web-assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def spa_fallback(full_path: str):
            if full_path == "api" or full_path.startswith("api/") or full_path == "ws":
                return JSONResponse(status_code=404, content={"code": "not_found", "message": "not found"})
            candidate = (web_dir / full_path).resolve()
            if full_path and candidate.is_file() and web_dir in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(index_html)

    return app
