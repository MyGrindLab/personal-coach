"""FastAPI app for the Mini App (`uvicorn app.api.main:app`). Routes live under /api/v1.

Every route except `/healthz` authenticates with Telegram initData (`api/deps.py`).
Errors use the `{"error": {"code", "message"}}` shape (`api/errors.py`).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.errors import install_error_handlers
from app.api.routes import (
    activities,
    credentials,
    goals,
    health,
    jobs,
    me,
    metrics,
    plan,
    profile,
    readiness,
    sync,
    uploads,
)
from app.config import get_settings
from app.db.session import dispose_engine, get_engine
from app.logging import configure_logging, get_logger

API_PREFIX = "/api/v1"

log = get_logger(__name__)


async def _healthz() -> JSONResponse:
    """`{"status": "ok"}` when the database answers, else 503."""
    try:
        async with get_engine().connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # any failure to reach the DB (asyncpg connect errors are unwrapped)
        log.warning("healthz.db_unavailable", error_type=type(exc).__name__)
        return JSONResponse(
            status_code=503,
            content={"error": {"code": "db_unavailable", "message": "database unavailable"}},
        )
    return JSONResponse(content={"status": "ok"})


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level, secrets=settings.logged_secrets)
    yield
    await dispose_engine()


def create_app() -> FastAPI:
    app = FastAPI(
        title="Personal Coach API",
        lifespan=_lifespan,
        docs_url=f"{API_PREFIX}/docs",
        openapi_url=f"{API_PREFIX}/openapi.json",
        redoc_url=None,
    )
    install_error_handlers(app)
    origin = get_settings().mini_app_origin.strip()
    if origin and not (origin.startswith("<") and origin.endswith(">")):
        # Requests are same-origin through the proxy in practice; this only admits the Mini App.
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[origin.rstrip("/")],
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Authorization", "Content-Type"],
        )

    v1 = APIRouter(prefix=API_PREFIX)
    v1.add_api_route("/healthz", _healthz, methods=["GET"], tags=["health"])
    for module in (
        me,
        credentials,
        sync,
        uploads,
        jobs,
        profile,
        health,
        goals,
        plan,
        metrics,
        activities,
        readiness,
    ):
        v1.include_router(module.router)
    app.include_router(v1)
    # Unprefixed alias for container healthchecks (no proxy in between).
    app.add_api_route("/healthz", _healthz, methods=["GET"], include_in_schema=False)
    return app


app = create_app()
