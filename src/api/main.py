"""
FastAPI application entrypoint.
Configures middleware, routers, lifespan events, and exception handlers.
"""
from __future__ import annotations

import json
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import structlog
from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from src.api.routes.admin import router as admin_router
from src.api.routes.query import router as query_router
from src.core.config import settings
from src.core.observability import get_logger, setup_observability
from src.db.qdrant import ensure_collection_exists
from src.db.tracker import init_db

log = get_logger(__name__)


# ── UTF-8 compatible JSON response ────────────────────────────────────────────
#
# Starlette's default JSONResponse uses ensure_ascii=False, which sends raw
# multi-byte UTF-8 in the response body.  PowerShell 5.1 on Windows interprets
# those bytes as Windows-1252, turning 'ë' (UTF-8: 0xC3 0xAB) into 'Ã«'.
#
# Using ensure_ascii=True encodes every non-ASCII character as \uXXXX inside
# the JSON string.  Any JSON parser — PowerShell, curl, Python, browsers —
# decodes ë back to 'ë' correctly, regardless of system locale or code page.
#
# This is the correct fix: the wire format stays UTF-8, but the JSON payload is
# pure ASCII so no client-side encoding interpretation can corrupt the text.

class UTF8JSONResponse(JSONResponse):
    """
    JSONResponse with ensure_ascii=True.

    All non-ASCII characters (Albanian ë, ç, ë etc.) are encoded as \\uXXXX
    escape sequences inside the JSON string.  Every client decodes these
    correctly regardless of system encoding.
    """
    media_type = "application/json; charset=utf-8"

    def render(self, content: Any) -> bytes:
        return json.dumps(
            content,
            ensure_ascii=True,   # ë instead of ë — universally safe
            allow_nan=False,
            indent=None,
            separators=(",", ":"),
        ).encode("utf-8")


# ── Startup / shutdown ────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Startup and shutdown lifecycle hooks."""
    setup_observability()
    log.info("app_startup_begin", model=settings.openai_model)

    await init_db()
    log.info("tracker_db_ready")

    await ensure_collection_exists()
    log.info("qdrant_ready", collection=settings.qdrant_collection)

    log.info("app_startup_complete", host=settings.api_host, port=settings.api_port)

    yield

    log.info("app_shutdown")


# ── App factory ───────────────────────────────────────────────────────────────

def create_app() -> FastAPI:
    app = FastAPI(
        title="Kosovo Legal AI Engine",
        description=(
            "Enterprise-grade AI-powered legal research system for the laws of Kosovo. "
            "Multi-agent architecture with hybrid semantic + keyword search over the "
            "Kosovo Official Gazette corpus."
        ),
        version="1.0.0",
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=lifespan,
        default_response_class=UTF8JSONResponse,   # ← ASCII-safe JSON everywhere
    )

    # CORS
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )

    # Request timing + rate-limit header injection
    @app.middleware("http")
    async def add_request_timing(request: Request, call_next):
        start = time.perf_counter()
        structlog.contextvars.bind_contextvars(
            path=request.url.path,
            method=request.method,
        )
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - start) * 1000
        response.headers["X-Process-Time-Ms"] = f"{elapsed_ms:.1f}"

        rl_remaining = getattr(request.state, "rate_limit_remaining", None)
        rl_limit     = getattr(request.state, "rate_limit_limit",     None)
        if rl_remaining is not None:
            response.headers["X-RateLimit-Remaining"] = str(rl_remaining)
            response.headers["X-RateLimit-Limit"]     = str(rl_limit)

        log.info(
            "http_request",
            status=response.status_code,
            elapsed_ms=round(elapsed_ms, 1),
        )
        structlog.contextvars.clear_contextvars()
        return response

    # Global exception handler — uses ASCII-safe response too
    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception):
        log.error("unhandled_exception", error=str(exc), path=request.url.path)
        return UTF8JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "An unexpected error occurred. Please try again."},
        )

    app.include_router(query_router, prefix="/api/v1")
    app.include_router(admin_router, prefix="/api/v1")

    @app.get("/", tags=["Root"])
    async def root():
        return {
            "service": "Kosovo Legal AI Engine",
            "version":  "1.0.0",
            "docs":     "/docs",
            "health":   "/api/v1/admin/health",
        }

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "src.api.main:app",
        host=settings.api_host,
        port=settings.api_port,
        reload=settings.api_debug,
        log_config=None,
    )
