"""Health and readiness endpoints for the Gateway service."""

from __future__ import annotations

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse

from app.routing.policies import SUPPORTED_POLICIES

router = APIRouter(tags=["Health"])


@router.get("/health")
async def health_check(request: Request) -> dict[str, object]:
    """Liveness check returning service status and safe provider availability flags."""
    settings = request.app.state.settings
    registry = request.app.state.providers
    return {
        "status": "ok",
        "service": settings.service_name,
        "version": settings.service_version,
        "environment": settings.environment,
        "providers": registry.status_summary(),
    }


@router.get("/health/ready")
async def readiness_check(request: Request) -> JSONResponse:
    """Readiness check verifying PostgreSQL and Redis connectivity."""
    settings = request.app.state.settings
    db_ok, db_detail = await request.app.state.db.check_health()
    redis_ok, redis_detail = await request.app.state.redis.check_health()
    ready = db_ok and redis_ok

    payload = {
        "status": "ready" if ready else "degraded",
        "service": settings.service_name,
        "version": settings.service_version,
        "checks": {
            "database": {"status": "ok" if db_ok else "error", "detail": db_detail},
            "redis": {"status": "ok" if redis_ok else "error", "detail": redis_detail},
        },
    }
    return JSONResponse(
        status_code=status.HTTP_200_OK if ready else status.HTTP_503_SERVICE_UNAVAILABLE,
        content=payload,
    )


@router.get("/health/routing")
async def routing_status(request: Request) -> dict[str, object]:
    """Return non-secret M2 routing policy and circuit breaker states."""
    settings = request.app.state.settings
    registry = request.app.state.providers
    breaker = request.app.state.circuit_breaker

    provider_states = {}
    for name, provider in registry.all().items():
        snap = await breaker.get_snapshot(name)
        provider_states[name] = {
            "configured": provider.is_configured,
            "default_model": provider.default_model,
            "circuit_breaker": snap.to_dict(),
        }

    return {
        "status": "ok",
        "fallback_enabled": settings.routing_fallback_enabled,
        "max_retries": settings.routing_max_retries,
        "circuit_breaker_enabled": settings.circuit_breaker_enabled,
        "supported_policies": list(SUPPORTED_POLICIES),
        "providers": provider_states,
    }


@router.get("/health/observability")
async def observability_status(request: Request) -> dict[str, object]:
    """Return non-secret M7 async trace pipeline health and enqueue metrics."""
    settings = request.app.state.settings
    tracer = request.app.state.tracer
    queue_len = await tracer.queue_length()
    return {
        "status": "ok",
        "trace_enabled": settings.trace_enabled,
        "redis_mode": settings.trace_redis_mode,
        "stream_key": settings.trace_stream_key,
        "stream_length": queue_len,
        "producer": tracer.stats.snapshot(),
    }
