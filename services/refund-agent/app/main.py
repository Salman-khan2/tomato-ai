"""FastAPI application for the Tomato AI Refund Resolution Reference Agent (M8)."""

from __future__ import annotations

import logging
import re
import secrets
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import GatewayCaller, run_refund_agent_turn
from app.config import Settings, get_settings
from app.database import DatabaseManager
from app.policy import RefundPolicyConfig
from app.seed import seed_sample_data
from app.service import (
    RefundServiceError,
    check_order_eligibility,
    create_refund_request,
    get_customer_orders,
    get_order_details,
    get_refund_status,
    list_customers,
    simulate_refund_processing,
)

logger = logging.getLogger("tomato.refund_agent")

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


class ChatMessageInput(BaseModel):
    role: str = Field(..., pattern="^(user|assistant)$")
    content: str = Field(..., min_length=1, max_length=4000)


class ChatRequest(BaseModel):
    customer_id: str = Field(..., min_length=1, max_length=32)
    messages: list[ChatMessageInput] = Field(..., min_length=1, max_length=40)
    confirm_refund: bool = False
    session_id: str | None = Field(default=None, max_length=64)


class CheckEligibilityRequest(BaseModel):
    customer_id: str = Field(..., min_length=1, max_length=32)
    requested_amount: Decimal | None = Field(default=None, gt=0)


class CreateRefundRequestBody(BaseModel):
    customer_id: str = Field(..., min_length=1, max_length=32)
    amount: Decimal = Field(..., gt=0)
    reason: str = Field(..., min_length=2, max_length=300)
    confirmed: bool = False
    idempotency_key: str | None = Field(default=None, max_length=128)


class SimulateProcessingBody(BaseModel):
    target_status: str = Field(..., pattern="^(processed|failed)$")
    note: str = Field(default="", max_length=300)


async def get_db_session(request: Request):
    async for session in request.app.state.db.session():
        yield session


def require_service_auth(
    request: Request,
    authorization: str | None = Header(default=None),
    x_service_token: str | None = Header(default=None),
) -> None:
    """Enforce REFUND_AGENT_SERVICE_TOKEN (mandatory outside local development/test)."""
    settings = request.app.state.settings
    expected = settings.refund_agent_service_token
    if not expected:
        if settings.environment in ("staging", "production"):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Refund Agent service authentication must be configured outside local development.",
            )
        return
    provided = x_service_token
    if not provided and authorization and authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()
    if not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing Refund Agent service token.",
        )


def create_app(
    *,
    settings: Settings | None = None,
    db_manager: DatabaseManager | None = None,
    gateway_caller: GatewayCaller | None = None,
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
    db = db_manager or DatabaseManager(cfg)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if cfg.refund_agent_seed_on_startup:
            try:
                res = await seed_sample_data(db.session_factory)
                logger.info("Refund Agent startup seed complete: %s", res)
            except Exception as exc:
                logger.warning("Refund Agent startup seed skipped: %s", type(exc).__name__)
        yield
        if owns_db:
            await db.dispose()

    app = FastAPI(
        title="Tomato AI Platform — Refund Resolution Agent (M8)",
        description="Reference AI agent calling LLMs exclusively through Tomato AI Gateway.",
        version=cfg.service_version,
        lifespan=lifespan,
    )
    app.state.settings = cfg
    app.state.db = db
    app.state.gateway_caller = gateway_caller

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Service-Token", "X-Tomato-Session-Id"],
    )

    @app.get("/health")
    async def health() -> dict[str, Any]:
        """Liveness probe (does not fail on unmigrated schema)."""
        gw_configured = bool(cfg.refund_agent_api_key or app.state.gateway_caller)
        return {
            "status": "ok",
            "service": cfg.service_name,
            "version": cfg.service_version,
            "gateway_url": cfg.gateway_url,
            "gateway_configured": gw_configured,
            "gateway_status": "configured" if gw_configured else "missing_team_key_env",
            "prompt_registry_enabled": cfg.refund_agent_use_prompt_registry,
            "simulated_refunds_only": True,
        }

    @app.get("/health/ready")
    async def readiness() -> JSONResponse:
        """Readiness probe verifying database connectivity AND required M8 schema tables."""
        db_ok, db_detail = await db.check_health(verify_schema=True)
        gw_configured = bool(cfg.refund_agent_api_key or app.state.gateway_caller)
        payload = {
            "status": "ready" if db_ok else "degraded",
            "service": cfg.service_name,
            "version": cfg.service_version,
            "checks": {
                "database": {"status": "ok" if db_ok else "error", "detail": db_detail},
                "gateway_auth": {
                    "status": "ok" if gw_configured else "warning",
                    "detail": "configured" if gw_configured else "missing_REFUND_AGENT_API_KEY",
                },
            },
        }
        return JSONResponse(
            status_code=status.HTTP_200_OK if db_ok else status.HTTP_503_SERVICE_UNAVAILABLE,
            content=payload,
        )

    @app.get("/api/diagnostics", dependencies=[Depends(require_service_auth)])
    async def diagnostics() -> dict[str, Any]:
        return {
            "gateway_url": cfg.gateway_url,
            "model": cfg.refund_agent_model,
            "prompt_registry_enabled": cfg.refund_agent_use_prompt_registry,
            "prompt_name": cfg.refund_agent_prompt_name,
            "prompt_version": cfg.refund_agent_prompt_version,
            "refund_window_days": cfg.refund_window_days,
            "simulated_only": True,
        }

    @app.get("/api/customers", dependencies=[Depends(require_service_auth)])
    async def list_customers_endpoint(session: AsyncSession = Depends(get_db_session)) -> list[dict[str, Any]]:
        return await list_customers(session)

    @app.get("/api/customers/{customer_id}/orders", dependencies=[Depends(require_service_auth)])
    async def customer_orders_endpoint(
        customer_id: str, session: AsyncSession = Depends(get_db_session)
    ) -> list[dict[str, Any]]:
        return await get_customer_orders(session, customer_id)

    @app.get("/api/orders/{order_id}", dependencies=[Depends(require_service_auth)])
    async def get_order_endpoint(
        order_id: str,
        customer_id: str = Query(..., min_length=1),
        session: AsyncSession = Depends(get_db_session),
    ) -> dict[str, Any]:
        try:
            return await get_order_details(session, order_id=order_id, customer_id=customer_id)
        except RefundServiceError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    @app.post("/api/orders/{order_id}/check-eligibility", dependencies=[Depends(require_service_auth)])
    async def check_eligibility_endpoint(
        order_id: str,
        payload: CheckEligibilityRequest,
        session: AsyncSession = Depends(get_db_session),
    ) -> dict[str, Any]:
        policy = RefundPolicyConfig.from_settings(cfg)
        decision = await check_order_eligibility(
            session,
            order_id=order_id,
            customer_id=payload.customer_id,
            policy=policy,
            requested_amount=payload.requested_amount,
        )
        return decision.to_dict()

    @app.post(
        "/api/orders/{order_id}/refunds",
        status_code=status.HTTP_201_CREATED,
        dependencies=[Depends(require_service_auth)],
    )
    async def create_refund_endpoint(
        order_id: str,
        payload: CreateRefundRequestBody,
        session: AsyncSession = Depends(get_db_session),
    ) -> dict[str, Any]:
        policy = RefundPolicyConfig.from_settings(cfg)
        try:
            return await create_refund_request(
                session,
                order_id=order_id,
                customer_id=payload.customer_id,
                amount=payload.amount,
                reason=payload.reason,
                policy=policy,
                confirmed=payload.confirmed,
                idempotency_key=payload.idempotency_key,
                actor="customer-api",
            )
        except RefundServiceError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    @app.get("/api/refunds/{refund_id}", dependencies=[Depends(require_service_auth)])
    async def get_refund_endpoint(
        refund_id: str,
        customer_id: str = Query(..., min_length=1),
        session: AsyncSession = Depends(get_db_session),
    ) -> dict[str, Any]:
        try:
            return await get_refund_status(session, refund_id=refund_id, customer_id=customer_id)
        except RefundServiceError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    @app.post("/api/refunds/{refund_id}/simulate-processing", dependencies=[Depends(require_service_auth)])
    async def simulate_processing_endpoint(
        refund_id: str,
        payload: SimulateProcessingBody,
        session: AsyncSession = Depends(get_db_session),
    ) -> dict[str, Any]:
        try:
            return await simulate_refund_processing(
                session,
                refund_id=refund_id,
                target_status=payload.target_status,
                note=payload.note,
            )
        except RefundServiceError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    @app.post("/api/chat", dependencies=[Depends(require_service_auth)])
    async def chat_endpoint(
        payload: ChatRequest,
        request: Request,
        session: AsyncSession = Depends(get_db_session),
    ) -> JSONResponse:
        result = await run_refund_agent_turn(
            session,
            settings=cfg,
            customer_id=payload.customer_id,
            messages=[m.model_dump() for m in payload.messages],
            confirm_refund=payload.confirm_refund,
            session_id=payload.session_id,
            gateway_caller=getattr(request.app.state, "gateway_caller", None),
        )
        return JSONResponse(
            status_code=result.status_code,
            content={
                "reply": result.reply,
                "tool_executions": result.tool_executions,
                "pending_confirmation": result.pending_confirmation,
                "gateway_request_ids": result.gateway_request_ids,
                "prompt_version": result.prompt_version,
                "error": result.error,
                "is_simulated": True,
            },
        )

    return app


app = create_app()
