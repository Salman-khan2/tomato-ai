"""Health and readiness endpoints for the Control Plane service."""

from __future__ import annotations

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse

router = APIRouter(tags=["Health"])


@router.get("/health")
async def health_check(request: Request) -> dict[str, object]:
    settings = request.app.state.settings
    return {
        "status": "ok",
        "service": settings.service_name,
        "version": settings.service_version,
        "environment": settings.environment,
        "providers": {
            "openai": {
                "configured": settings.openai_configured,
                "default_model": settings.openai_model,
            },
            "gemini": {
                "configured": settings.gemini_configured,
                "default_model": settings.gemini_model,
            },
        },
    }


@router.get("/health/ready")
async def readiness_check(request: Request) -> JSONResponse:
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
