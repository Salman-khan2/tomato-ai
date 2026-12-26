"""Transaction-safe order lookup, refund creation, and simulated processing service (M8)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import Customer, Order, Refund, RefundAuditLog
from app.policy import EligibilityDecision, RefundPolicyConfig, evaluate_refund_eligibility

_ORDER_LOCKS: dict[str, asyncio.Lock] = {}


def _order_lock(order_id: str) -> asyncio.Lock:
    lock = _ORDER_LOCKS.get(order_id)
    if lock is None:
        lock = asyncio.Lock()
        _ORDER_LOCKS[order_id] = lock
    return lock


class RefundServiceError(Exception):
    def __init__(self, message: str, *, status_code: int = 400, code: str = "refund_error") -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


def serialize_order(order: Order) -> dict[str, Any]:
    return {
        "order_id": order.id,
        "customer_id": order.customer_id,
        "order_date": order.order_date.isoformat(),
        "order_status": order.order_status,
        "total_amount": str(Decimal(str(order.total_amount)).quantize(Decimal("0.01"))),
        "currency": order.currency,
        "payment_status": order.payment_status,
        "delivery_status": order.delivery_status,
        "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
        "items": [
            {
                "item_id": str(item.id),
                "product_name": item.product_name,
                "quantity": item.quantity,
                "unit_price": str(Decimal(str(item.unit_price)).quantize(Decimal("0.01"))),
                "item_status": item.item_status,
            }
            for item in (order.items or [])
        ],
        "refunds": [serialize_refund(r, include_audit=False) for r in (order.refunds or [])],
    }


def serialize_refund(refund: Refund, *, include_audit: bool = True) -> dict[str, Any]:
    data: dict[str, Any] = {
        "refund_id": refund.id,
        "order_id": refund.order_id,
        "customer_id": refund.customer_id,
        "refund_amount": str(Decimal(str(refund.refund_amount)).quantize(Decimal("0.01"))),
        "refund_reason": refund.refund_reason,
        "refund_status": refund.refund_status,
        "is_simulated": True,
        "note": "Simulated demo refund — no real payment transaction was executed.",
        "created_at": refund.created_at.isoformat() if refund.created_at else None,
        "processed_at": refund.processed_at.isoformat() if refund.processed_at else None,
    }
    if include_audit:
        data["audit_history"] = [
            {
                "previous_status": a.previous_status,
                "new_status": a.new_status,
                "note": a.note,
                "actor": a.actor,
                "created_at": a.created_at.isoformat() if a.created_at else None,
            }
            for a in sorted(
                refund.audit_logs or [],
                key=lambda x: x.created_at or datetime.min.replace(tzinfo=timezone.utc),
            )
        ]
    return data


async def list_customers(session: AsyncSession) -> list[dict[str, Any]]:
    rows = (await session.execute(select(Customer).order_by(Customer.id.asc()))).scalars().all()
    return [
        {"customer_id": c.id, "name": c.name, "email": c.email, "phone": c.phone}
        for c in rows
    ]


async def get_customer_orders(session: AsyncSession, customer_id: str) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            select(Order)
            .options(selectinload(Order.items), selectinload(Order.refunds))
            .where(Order.customer_id == customer_id)
            .order_by(Order.order_date.desc())
        )
    ).scalars().all()
    return [serialize_order(o) for o in rows]


async def get_order_details(
    session: AsyncSession,
    *,
    order_id: str,
    customer_id: str,
) -> dict[str, Any]:
    order = (
        await session.execute(
            select(Order)
            .options(selectinload(Order.items), selectinload(Order.refunds))
            .where(Order.id == order_id)
        )
    ).scalar_one_or_none()
    if order is None:
        raise RefundServiceError(f"Order '{order_id}' not found.", status_code=404, code="order_not_found")
    if order.customer_id != customer_id:
        raise RefundServiceError(
            "You do not have permission to view this order.",
            status_code=403,
            code="order_not_owned",
        )
    return serialize_order(order)


async def check_order_eligibility(
    session: AsyncSession,
    *,
    order_id: str,
    customer_id: str,
    policy: RefundPolicyConfig,
    requested_amount: Decimal | None = None,
) -> EligibilityDecision:
    order = (
        await session.execute(
            select(Order)
            .options(selectinload(Order.refunds))
            .where(Order.id == order_id)
        )
    ).scalar_one_or_none()
    return evaluate_refund_eligibility(
        order,
        customer_id=customer_id,
        existing_refunds=list(order.refunds or []) if order is not None else [],
        policy=policy,
        requested_amount=requested_amount,
    )


async def create_refund_request(
    session: AsyncSession,
    *,
    order_id: str,
    customer_id: str,
    amount: Decimal,
    reason: str,
    policy: RefundPolicyConfig,
    confirmed: bool,
    idempotency_key: str | None = None,
    actor: str = "refund-agent",
) -> dict[str, Any]:
    """Re-verify ALL rules inside a locked transaction and create a simulated pending refund."""
    if not confirmed:
        raise RefundServiceError(
            "Explicit customer confirmation is required before creating a refund request.",
            status_code=400,
            code="confirmation_required",
        )

    cleaned_reason = reason.strip()
    if not cleaned_reason:
        raise RefundServiceError("Refund reason is required.", status_code=400, code="reason_required")

    # Idempotency lookup before locking.
    if idempotency_key:
        existing = (
            await session.execute(
                select(Refund)
                .options(selectinload(Refund.audit_logs))
                .where(Refund.idempotency_key == idempotency_key)
            )
        ).scalar_one_or_none()
        if existing is not None:
            if existing.customer_id != customer_id:
                raise RefundServiceError("Invalid idempotency key.", status_code=409, code="conflict")
            return serialize_refund(existing)

    async with _order_lock(order_id):
        dialect = session.bind.dialect.name if session.bind is not None else "sqlite"
        stmt = select(Order).options(selectinload(Order.refunds)).where(Order.id == order_id)
        if dialect == "postgresql":
            stmt = stmt.with_for_update()
        order = (await session.execute(stmt)).scalar_one_or_none()

        decision = evaluate_refund_eligibility(
            order,
            customer_id=customer_id,
            existing_refunds=list(order.refunds or []) if order is not None else [],
            policy=policy,
            requested_amount=amount,
        )
        if not decision.eligible:
            status_code = 404 if decision.code == "order_not_found" else (
                403 if decision.code == "order_not_owned" else (
                    409 if decision.code in ("duplicate_pending_refund", "already_refunded") else 400
                )
            )
            raise RefundServiceError(decision.reason, status_code=status_code, code=decision.code)

        refund_id = f"REF-{uuid.uuid4().hex[:8].upper()}"
        norm_amount = Decimal(str(amount)).quantize(Decimal("0.01"))
        refund = Refund(
            id=refund_id,
            order_id=order_id,
            customer_id=customer_id,
            refund_amount=norm_amount,
            refund_reason=cleaned_reason[:300],
            refund_status="pending",
            idempotency_key=idempotency_key,
            is_simulated=True,
        )
        session.add(refund)
        session.add(
            RefundAuditLog(
                id=uuid.uuid4(),
                refund_id=refund_id,
                previous_status=None,
                new_status="pending",
                note="Simulated refund request created after explicit customer confirmation.",
                actor=actor,
            )
        )
        try:
            await session.commit()
        except IntegrityError as exc:
            await session.rollback()
            raise RefundServiceError(
                "Duplicate refund submission rejected.",
                status_code=409,
                code="duplicate_refund",
            ) from exc

        created = (
            await session.execute(
                select(Refund).options(selectinload(Refund.audit_logs)).where(Refund.id == refund_id)
            )
        ).scalar_one()
        return serialize_refund(created)


async def get_refund_status(
    session: AsyncSession,
    *,
    refund_id: str,
    customer_id: str,
) -> dict[str, Any]:
    refund = (
        await session.execute(
            select(Refund).options(selectinload(Refund.audit_logs)).where(Refund.id == refund_id)
        )
    ).scalar_one_or_none()
    if refund is None:
        raise RefundServiceError(f"Refund '{refund_id}' not found.", status_code=404, code="refund_not_found")
    if refund.customer_id != customer_id:
        raise RefundServiceError(
            "You do not have permission to view this refund.",
            status_code=403,
            code="refund_not_owned",
        )
    return serialize_refund(refund)


async def simulate_refund_processing(
    session: AsyncSession,
    *,
    refund_id: str,
    target_status: str,
    note: str = "",
    actor: str = "demo-simulator",
) -> dict[str, Any]:
    """Simulated state transition pending -> processed|failed (NO real payment movement)."""
    if target_status not in ("processed", "failed"):
        raise RefundServiceError(
            "target_status must be 'processed' or 'failed'.",
            status_code=400,
            code="invalid_status",
        )

    dialect = session.bind.dialect.name if session.bind is not None else "sqlite"
    stmt = (
        select(Refund)
        .options(selectinload(Refund.audit_logs), selectinload(Refund.order).selectinload(Order.refunds))
        .where(Refund.id == refund_id)
    )
    if dialect == "postgresql":
        stmt = stmt.with_for_update()
    refund = (await session.execute(stmt)).scalar_one_or_none()
    if refund is None:
        raise RefundServiceError(f"Refund '{refund_id}' not found.", status_code=404, code="refund_not_found")
    if refund.refund_status != "pending":
        raise RefundServiceError(
            f"Refund '{refund_id}' has already been finalized as '{refund.refund_status}'.",
            status_code=409,
            code="refund_already_processed",
        )

    prev = refund.refund_status
    refund.refund_status = target_status
    refund.processed_at = datetime.now(timezone.utc)
    if target_status == "processed" and refund.order is not None:
        total_processed = sum(
            (
                Decimal(str(r.refund_amount))
                for r in (refund.order.refunds or [])
                if r.refund_status == "processed"
            ),
            Decimal("0.00"),
        )
        if total_processed >= Decimal(str(refund.order.total_amount)):
            refund.order.payment_status = "refunded"

    session.add(
        RefundAuditLog(
            id=uuid.uuid4(),
            refund_id=refund.id,
            previous_status=prev,
            new_status=target_status,
            note=(note.strip() or f"Simulated transition to {target_status} (demo only).")[:300],
            actor=actor,
        )
    )
    await session.commit()
    refreshed = (
        await session.execute(
            select(Refund)
            .options(selectinload(Refund.audit_logs))
            .where(Refund.id == refund_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    return serialize_refund(refreshed)
