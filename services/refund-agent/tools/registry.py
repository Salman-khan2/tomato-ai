"""Explicit allowlisted tools with Pydantic validation & ownership enforcement (M8).

Security rules:
- NEVER execute arbitrary code or dynamic SQL requested by the LLM.
- ALWAYS enforce ``customer_id`` ownership against the authenticated session customer.
- ``create_refund_request`` requires BOTH tool arg ``confirmed=True`` AND explicit
  backend confirmation permission from the user request (``allow_create_refund=True``).
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.policy import RefundPolicyConfig
from app.service import (
    RefundServiceError,
    check_order_eligibility,
    create_refund_request,
    get_customer_orders,
    get_order_details,
    get_refund_status,
)


class GetOrderDetailsArgs(BaseModel):
    order_id: str = Field(..., min_length=1, max_length=32)


class CheckEligibilityArgs(BaseModel):
    order_id: str = Field(..., min_length=1, max_length=32)
    customer_id: str = Field(..., min_length=1, max_length=32)
    requested_amount: Decimal | None = Field(default=None, gt=0)


class GetCustomerOrdersArgs(BaseModel):
    customer_id: str = Field(..., min_length=1, max_length=32)


class CreateRefundRequestArgs(BaseModel):
    order_id: str = Field(..., min_length=1, max_length=32)
    customer_id: str = Field(..., min_length=1, max_length=32)
    amount: Decimal = Field(..., gt=0)
    reason: str = Field(..., min_length=2, max_length=300)
    confirmed: bool = False


class GetRefundStatusArgs(BaseModel):
    refund_id: str = Field(..., min_length=1, max_length=32)


OPENAI_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_order_details",
            "description": "Retrieve order details, items, payment/delivery status, and refund history.",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string", "description": "Order ID, e.g. ORD-1001"}},
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_refund_eligibility",
            "description": "Check deterministic backend refund eligibility for an order.",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "string"},
                    "customer_id": {"type": "string"},
                    "requested_amount": {"type": "number", "description": "Optional requested refund INR amount"},
                },
                "required": ["order_id", "customer_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_customer_orders",
            "description": "List recent orders and refund statuses for the authenticated customer.",
            "parameters": {
                "type": "object",
                "properties": {"customer_id": {"type": "string"}},
                "required": ["customer_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_refund_request",
            "description": "Create a simulated pending refund request ONLY after explicit customer confirmation.",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "string"},
                    "customer_id": {"type": "string"},
                    "amount": {"type": "number"},
                    "reason": {"type": "string"},
                    "confirmed": {"type": "boolean"},
                },
                "required": ["order_id", "customer_id", "amount", "reason", "confirmed"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_refund_status",
            "description": "Retrieve simulated refund status, amount, order ID, and timestamps.",
            "parameters": {
                "type": "object",
                "properties": {"refund_id": {"type": "string"}},
                "required": ["refund_id"],
            },
        },
    },
]

ALLOWED_TOOL_NAMES = frozenset(t["function"]["name"] for t in OPENAI_TOOL_DEFINITIONS)


async def execute_allowlisted_tool(
    session: AsyncSession,
    *,
    tool_name: str,
    raw_arguments: str | dict[str, Any],
    session_customer_id: str,
    policy: RefundPolicyConfig,
    allow_create_refund: bool = False,
) -> dict[str, Any]:
    """Validate and execute one allowlisted tool safely."""
    if tool_name not in ALLOWED_TOOL_NAMES:
        return {"error": f"Unknown or disallowed tool '{tool_name}'.", "code": "unknown_tool"}

    if isinstance(raw_arguments, str):
        try:
            args_dict = json.loads(raw_arguments) if raw_arguments.strip() else {}
        except json.JSONDecodeError:
            return {"error": "Malformed JSON arguments for tool call.", "code": "invalid_arguments"}
    elif isinstance(raw_arguments, dict):
        args_dict = raw_arguments
    else:
        return {"error": "Tool arguments must be a JSON object.", "code": "invalid_arguments"}

    if not isinstance(args_dict, dict):
        return {"error": "Tool arguments must be a JSON object.", "code": "invalid_arguments"}

    try:
        if tool_name == "get_order_details":
            parsed = GetOrderDetailsArgs.model_validate(args_dict)
            return await get_order_details(
                session, order_id=parsed.order_id.strip(), customer_id=session_customer_id
            )

        if tool_name == "check_refund_eligibility":
            parsed = CheckEligibilityArgs.model_validate(args_dict)
            if parsed.customer_id.strip() != session_customer_id:
                return {
                    "error": "Customer ownership mismatch.",
                    "code": "order_not_owned",
                    "eligible": False,
                }
            decision = await check_order_eligibility(
                session,
                order_id=parsed.order_id.strip(),
                customer_id=session_customer_id,
                policy=policy,
                requested_amount=parsed.requested_amount,
            )
            return decision.to_dict()

        if tool_name == "get_customer_orders":
            parsed = GetCustomerOrdersArgs.model_validate(args_dict)
            if parsed.customer_id.strip() != session_customer_id:
                return {"error": "Cannot access another customer's orders.", "code": "forbidden"}
            orders = await get_customer_orders(session, session_customer_id)
            return {"customer_id": session_customer_id, "orders": orders}

        if tool_name == "create_refund_request":
            parsed = CreateRefundRequestArgs.model_validate(args_dict)
            if parsed.customer_id.strip() != session_customer_id:
                return {"error": "Cannot create refund for another customer.", "code": "forbidden"}
            if not allow_create_refund or not parsed.confirmed:
                return {
                    "error": "Explicit customer confirmation is required before creating a refund request.",
                    "code": "confirmation_required",
                    "pending_confirmation": {
                        "order_id": parsed.order_id.strip(),
                        "customer_id": session_customer_id,
                        "amount": str(Decimal(str(parsed.amount)).quantize(Decimal("0.01"))),
                        "reason": parsed.reason.strip(),
                    },
                }
            return await create_refund_request(
                session,
                order_id=parsed.order_id.strip(),
                customer_id=session_customer_id,
                amount=parsed.amount,
                reason=parsed.reason,
                policy=policy,
                confirmed=True,
                actor="refund-agent-tool",
            )

        if tool_name == "get_refund_status":
            parsed = GetRefundStatusArgs.model_validate(args_dict)
            return await get_refund_status(
                session, refund_id=parsed.refund_id.strip(), customer_id=session_customer_id
            )
    except ValidationError as exc:
        return {
            "error": "Invalid tool arguments.",
            "code": "invalid_arguments",
            "fields": [str(e.get("loc")) for e in exc.errors()],
        }
    except RefundServiceError as exc:
        return {"error": exc.message, "code": exc.code}

    return {"error": "Tool execution unreachable.", "code": "internal_error"}
