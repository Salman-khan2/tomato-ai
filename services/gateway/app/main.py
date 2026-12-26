"""FastAPI application factory for the Tomato AI Gateway."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.accounting.budgets import BudgetManager
from app.accounting.pricing import PricingRegistry
from app.api.chat import router as chat_router
from app.api.eval_hooks import router as eval_hooks_router
from app.api.health import router as health_router
from app.cache.embeddings import EmbeddingService
from app.cache.store import SemanticCacheStore
from app.core.config import Settings, get_settings
from app.core.database import DatabaseManager
from app.core.logging import configure_logging
from app.core.redis_client import RedisManager
from app.guardrails.engine import GuardrailsEngine
from app.middleware.rate_limit import SlidingWindowRateLimiter
from app.observability.tracer import TraceProducer
from app.providers.registry import ProviderRegistry
from app.routing.circuit_breaker import RedisCircuitBreaker
from app.routing.resilience import ResilientExecutor
from app.routing.selector import ProviderSelector

logger = logging.getLogger(__name__)


def create_app(
    *,
    settings: Settings | None = None,
    db_manager: DatabaseManager | None = None,
    redis_manager: RedisManager | None = None,
    provider_registry: ProviderRegistry | None = None,
    circuit_breaker: RedisCircuitBreaker | None = None,
    executor: ResilientExecutor | None = None,
    pricing_registry: PricingRegistry | None = None,
    budget_manager: BudgetManager | None = None,
    rate_limiter: SlidingWindowRateLimiter | None = None,
    embedding_service: EmbeddingService | None = None,
    cache_store: SemanticCacheStore | None = None,
    guardrails_engine: GuardrailsEngine | None = None,
    trace_producer: TraceProducer | None = None,
) -> FastAPI:
    """Create and configure the Gateway FastAPI application."""
    cfg = settings or get_settings()
    configure_logging(cfg.log_level)

    owns_db = db_manager is None
    owns_redis = redis_manager is None
    owns_providers = provider_registry is None
    owns_embeddings = embedding_service is None

    db = db_manager or DatabaseManager(cfg)
    redis = redis_manager or RedisManager(cfg)
    providers = provider_registry or ProviderRegistry.from_settings(cfg)
    selector = ProviderSelector(
        providers,
        fallback_provider=cfg.default_provider,
        quality_scores=cfg.quality_score_map,
    )
    breaker = circuit_breaker or RedisCircuitBreaker(
        getattr(redis, "client", None),
        enabled=cfg.circuit_breaker_enabled,
        failure_threshold=cfg.circuit_breaker_failure_threshold,
        recovery_timeout_seconds=cfg.circuit_breaker_recovery_timeout_seconds,
        half_open_success_threshold=cfg.circuit_breaker_half_open_success_threshold,
        key_prefix=cfg.circuit_breaker_key_prefix,
    )
    resilient_executor = executor or ResilientExecutor(
        breaker,
        max_retries=cfg.routing_max_retries,
        base_delay_seconds=cfg.routing_retry_base_delay_seconds,
        max_delay_seconds=cfg.routing_retry_max_delay_seconds,
        fallback_enabled=cfg.routing_fallback_enabled,
    )
    pricing = pricing_registry or PricingRegistry.from_json(cfg.model_pricing_json)
    budgets = budget_manager or BudgetManager(
        db.session_factory,
        pricing,
        reservation_ttl_seconds=cfg.budget_reservation_ttl_seconds,
    )
    limiter = rate_limiter or SlidingWindowRateLimiter(
        getattr(redis, "client", None),
        enabled=cfg.rate_limit_enabled,
        key_prefix=cfg.rate_limit_key_prefix,
        fail_mode=cfg.rate_limit_fail_mode,
    )
    embeddings = embedding_service or EmbeddingService(
        api_key=cfg.embedding_api_key or cfg.openai_api_key,
        model=cfg.embedding_model,
        base_url=cfg.embedding_base_url,
        dimensions=cfg.embedding_dimensions,
        timeout_seconds=cfg.embedding_timeout_seconds,
    )
    semantic_cache = cache_store or SemanticCacheStore(
        db.session_factory,
        default_ttl_seconds=cfg.cache_default_ttl_seconds,
        default_top_k=cfg.cache_top_k,
    )
    guardrails = guardrails_engine or GuardrailsEngine(db.session_factory)
    tracer = trace_producer or TraceProducer(
        getattr(redis, "client", None),
        enabled=cfg.trace_enabled,
        stream_key=cfg.trace_stream_key,
        maxlen=cfg.trace_stream_maxlen,
        redis_mode=cfg.trace_redis_mode,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        configured_pricing_keys = sorted(pricing.all_entries().keys())
        provider_models = {name: p.default_model for name, p in providers.all().items()}
        unpriced_defaults = [
            f"{name}/{model}"
            for name, model in sorted(provider_models.items())
            if pricing.lookup(name, model) is None
        ]
        logger.info(
            "Starting %s v%s (env=%s eval_mode=%s providers=%s pricing_entries=%d keys=%s)",
            cfg.service_name,
            cfg.service_version,
            cfg.environment,
            cfg.tomato_eval_mode,
            provider_models,
            len(configured_pricing_keys),
            configured_pricing_keys,
        )
        if unpriced_defaults:
            logger.warning(
                "Active provider default models have NO matching pricing entry: %s "
                "(check OPENAI_MODEL / GEMINI_MODEL vs MODEL_PRICING_JSON; "
                "budget-enabled requests will return HTTP 503 pricing_unavailable).",
                ", ".join(unpriced_defaults),
            )
        try:
            yield
        finally:
            if owns_embeddings:
                await embeddings.close()
            if owns_providers:
                await providers.close_all()
            if owns_redis:
                await redis.close()
            if owns_db:
                await db.dispose()
            logger.info("Stopped %s", cfg.service_name)

    app = FastAPI(
        title="Tomato AI Platform — Gateway",
        description="OpenAI-compatible internal LLM gateway for product teams (M1 Foundation).",
        version=cfg.service_version,
        lifespan=lifespan,
    )

    app.state.settings = cfg
    app.state.db = db
    app.state.redis = redis
    app.state.providers = providers
    app.state.selector = selector
    app.state.circuit_breaker = breaker
    app.state.executor = resilient_executor
    app.state.pricing = pricing
    app.state.budgets = budgets
    app.state.rate_limiter = limiter
    app.state.embeddings = embeddings
    app.state.cache_store = semantic_cache
    app.state.guardrails = guardrails
    app.state.tracer = tracer

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-Tomato-Chaos",
            "X-Tomato-No-Cache",
            "X-Tomato-Prompt-Version",
            "X-Tomato-Prompt-Name",
            "X-Tomato-Json-Schema",
            "X-Tomato-Eval-Run-Id",
            "X-Tomato-Eval-Combo-Id",
        ],
    )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
        if isinstance(exc.detail, dict) and "error" in exc.detail:
            return JSONResponse(
                status_code=exc.status_code,
                content=exc.detail,
                headers=exc.headers,
            )
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "message": str(exc.detail),
                    "type": "http_error",
                    "code": None,
                }
            },
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # Omit raw input payloads so request bodies/secrets are never echoed in errors.
        sanitized = [
            {"loc": err.get("loc"), "msg": err.get("msg"), "type": err.get("type")}
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={
                "error": {
                    "message": f"Invalid request payload: {sanitized}",
                    "type": "invalid_request_error",
                    "code": "validation_error",
                }
            },
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
        logger.error("Unhandled gateway exception: %s", type(exc).__name__)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "error": {
                    "message": "An internal gateway error occurred.",
                    "type": "internal_error",
                    "code": "internal_error",
                }
            },
        )

    app.include_router(health_router)
    app.include_router(eval_hooks_router)
    app.include_router(chat_router)
    return app


app = create_app()
