"""FastAPI application factory for the Tomato AI Control Plane."""

from __future__ import annotations

import logging
import re
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api_keys.router import router as api_keys_router
from app.budgets.router import router as budgets_router
from app.cache.router import router as cache_router
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager
from app.core.redis_client import RedisManager
from app.evaluations.datasets_router import router as datasets_router
from app.evaluations.router import router as evaluations_router
from app.guardrails.router import router as guardrails_router
from app.health import router as health_router
from app.observability.router import router as observability_router
from app.policies.router import router as policies_router
from app.prompts.router import router as prompts_router
from app.teams.router import router as teams_router

logger = logging.getLogger(__name__)

_SECRET_LOG_RE = re.compile(
    r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*|tmt_[a-f0-9]{8}_[A-Za-z0-9\-_]+|sk-[A-Za-z0-9\-_]{10,}|AIza[0-9A-Za-z\-_]{20,}",
    re.IGNORECASE,
)


class _SecretRedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _SECRET_LOG_RE.sub("[REDACTED]", record.msg)
        if record.args:
            args = record.args if isinstance(record.args, tuple) else (record.args,)
            record.args = tuple(
                _SECRET_LOG_RE.sub("[REDACTED]", a) if isinstance(a, str) else a for a in args
            )
        return True


def create_app(
    *,
    settings: Settings | None = None,
    db_manager: DatabaseManager | None = None,
    redis_manager: RedisManager | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, _SecretRedactingFilter) for f in handler.filters):
            handler.addFilter(_SecretRedactingFilter())

    owns_db = db_manager is None
    owns_redis = redis_manager is None

    db = db_manager or DatabaseManager(cfg)
    redis = redis_manager or RedisManager(cfg)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        logger.info("Starting %s v%s (env=%s)", cfg.service_name, cfg.service_version, cfg.environment)
        try:
            yield
        finally:
            if owns_redis:
                await redis.close()
            if owns_db:
                await db.dispose()
            logger.info("Stopped %s", cfg.service_name)

    app = FastAPI(
        title="Tomato AI Platform — Control Plane",
        description="Admin APIs for managing teams, policies, and API keys (M1 Foundation).",
        version=cfg.service_version,
        lifespan=lifespan,
    )

    app.state.settings = cfg
    app.state.db = db
    app.state.redis = redis

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-Tomato-Actor",
            "X-Tomato-Eval-Api-Key",
        ],
    )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
        logger.error("Unhandled control-plane exception: %s", type(exc).__name__)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "An internal control-plane error occurred."},
        )

    app.include_router(health_router)
    app.include_router(budgets_router)
    app.include_router(cache_router)
    app.include_router(guardrails_router)
    app.include_router(prompts_router)
    app.include_router(datasets_router)
    app.include_router(evaluations_router)
    app.include_router(observability_router)
    app.include_router(teams_router)
    app.include_router(policies_router)
    app.include_router(api_keys_router)
    return app


app = create_app()
