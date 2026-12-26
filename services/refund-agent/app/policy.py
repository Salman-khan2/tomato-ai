"""Deterministic backend refund eligibility rules (M8).

The LLM can explain these results to customers, but can NEVER override them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from app.config import Settings
from app.models import Order, Refund


@dataclass(frozen=True)
class RefundPolicyConfig:
    refund_window_days: int = 30
    allow_cancelled_paid_orders: bool = True
    allow_pending_orders: bool = False
    allow_partial_refunds: bool = True
    block_duplicate_pending: bool = True

    @classmethod
    def from_settings(cls, settings: Settings) -> RefundPolicyConfig:
        return cls(
            refund_window_days=settings.refund_window_days,
            allow_cancelled_paid_orders=settings.allow_cancelled_paid_orders,
            allow_pending_orders=settings.allow_pending_orders,
            allow_partial_refunds=settings.allow_partial_refunds,
            block_duplicate_pending=settings.block_duplicate_pending,
        )


@dataclass(frozen=True)
class EligibilityDecision:
    eligible: bool
    code: str
    reason: str
    max_refundable_amount: Decimal
    already_refunded_amount: Decimal
    remaining_refundable_amount: Decimal
    applicable_policy: str
    required_next_action: str

    def to_dict(self) -> dict[str, object]:
        return {
            "eligible": self.eligible,
            "code": self.code,
            "reason": self.reason,
            "max_refundable_amount": str(self.max_refundable_amount),
            "already_refunded_amount": str(self.already_refunded_amount),
            "remaining_refundable_amount": str(self.remaining_refundable_amount),
            "applicable_policy": self.applicable_policy,
            "required_next_action": self.required_next_action,
            "is_simulated": True,
        }


def _to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def evaluate_refund_eligibility(
    order: Order | None,
    *,
    customer_id: str,
    existing_refunds: list[Refund],
    policy: RefundPolicyConfig,
    requested_amount: Decimal | None = None,
    now: datetime | None = None,
) -> EligibilityDecision:
    """Evaluate refund eligibility deterministically for an order and customer."""
    zero = Decimal("0.00")
    policy_label = (
        f"window={policy.refund_window_days}d; "
        f"cancelled_paid={'allowed' if policy.allow_cancelled_paid_orders else 'denied'}; "
        f"partial={'allowed' if policy.allow_partial_refunds else 'denied'}"
    )
    current_time = _to_utc(now) or datetime.now(timezone.utc)

    # 1. Order existence
    if order is None:
        return EligibilityDecision(
            eligible=False,
            code="order_not_found",
            reason="Order does not exist.",
            max_refundable_amount=zero,
            already_refunded_amount=zero,
            remaining_refundable_amount=zero,
            applicable_policy=policy_label,
            required_next_action="Ask customer to verify the order ID.",
        )

    # 2. Customer ownership check (never disclose order details across customers)
    if order.customer_id != customer_id:
        return EligibilityDecision(
            eligible=False,
            code="order_not_owned",
            reason="This order does not belong to the requesting customer.",
            max_refundable_amount=zero,
            already_refunded_amount=zero,
            remaining_refundable_amount=zero,
            applicable_policy="customer_ownership_required",
            required_next_action="Inform the customer that only their own orders can be accessed.",
        )

    total = Decimal(str(order.total_amount)).quantize(Decimal("0.01"))
    # Deduct both processed and pending refunds so concurrent/duplicate requests cannot overspend.
    active_refunds = [r for r in existing_refunds if r.refund_status in ("processed", "pending")]
    pending_refunds = [r for r in existing_refunds if r.refund_status == "pending"]
    already_refunded = sum(
        (Decimal(str(r.refund_amount)).quantize(Decimal("0.01")) for r in active_refunds),
        zero,
    )
    remaining = max(zero, total - already_refunded)

    # 3. Duplicate pending refund check (takes precedence over remaining=0 when a pending refund holds balance)
    if policy.block_duplicate_pending and pending_refunds:
        return EligibilityDecision(
            eligible=False,
            code="duplicate_pending_refund",
            reason=f"A pending refund request ({pending_refunds[0].id}) already exists for this order.",
            max_refundable_amount=total,
            already_refunded_amount=already_refunded,
            remaining_refundable_amount=remaining,
            applicable_policy="no_duplicate_pending_refund",
            required_next_action="Show the existing pending refund status instead of creating another.",
        )

    # 4. Payment status check
    if order.payment_status == "refunded" or (remaining == zero and already_refunded >= total):
        return EligibilityDecision(
            eligible=False,
            code="already_refunded",
            reason="This order has already been fully refunded.",
            max_refundable_amount=total,
            already_refunded_amount=already_refunded,
            remaining_refundable_amount=zero,
            applicable_policy=policy_label,
            required_next_action="Share existing refund status with the customer.",
        )
    if order.payment_status != "paid":
        return EligibilityDecision(
            eligible=False,
            code="payment_not_successful",
            reason=f"Refund requires successful payment (current payment_status='{order.payment_status}').",
            max_refundable_amount=zero,
            already_refunded_amount=already_refunded,
            remaining_refundable_amount=zero,
            applicable_policy=policy_label,
            required_next_action="Inform the customer that unpaid or failed payments cannot be refunded.",
        )

    # 5. Order status & eligibility window check
    if order.order_status == "pending":
        if not policy.allow_pending_orders:
            return EligibilityDecision(
                eligible=False,
                code="order_pending",
                reason="Pending orders are not eligible for refund under the current policy.",
                max_refundable_amount=zero,
                already_refunded_amount=already_refunded,
                remaining_refundable_amount=zero,
                applicable_policy=policy_label,
                required_next_action="Ask the customer to wait for order fulfillment or cancellation.",
            )
    elif order.order_status == "cancelled":
        if not policy.allow_cancelled_paid_orders:
            return EligibilityDecision(
                eligible=False,
                code="cancelled_order_not_refundable",
                reason="Cancelled orders are not eligible under the current policy.",
                max_refundable_amount=zero,
                already_refunded_amount=already_refunded,
                remaining_refundable_amount=zero,
                applicable_policy=policy_label,
                required_next_action="Escalate to human support.",
            )
    elif order.order_status == "delivered":
        ref_date = _to_utc(order.delivered_at) or _to_utc(order.order_date)
        if ref_date is not None:
            age_days = (current_time - ref_date).total_seconds() / 86400.0
            if age_days > policy.refund_window_days:
                return EligibilityDecision(
                    eligible=False,
                    code="refund_window_expired",
                    reason=(
                        f"Refund window of {policy.refund_window_days} days has expired "
                        f"(delivered {int(age_days)} days ago)."
                    ),
                    max_refundable_amount=total,
                    already_refunded_amount=already_refunded,
                    remaining_refundable_amount=zero,
                    applicable_policy=policy_label,
                    required_next_action="Politely inform the customer the order is outside the refund window.",
                )
    else:
        return EligibilityDecision(
            eligible=False,
            code="order_status_ineligible",
            reason=f"Orders with status '{order.order_status}' are not eligible for immediate refund.",
            max_refundable_amount=zero,
            already_refunded_amount=already_refunded,
            remaining_refundable_amount=zero,
            applicable_policy=policy_label,
            required_next_action="Wait until delivery is complete before requesting a refund.",
        )

    # 6. Requested amount checks
    if requested_amount is not None:
        req_amt = Decimal(str(requested_amount)).quantize(Decimal("0.01"))
        if req_amt <= zero:
            return EligibilityDecision(
                eligible=False,
                code="invalid_amount",
                reason="Requested refund amount must be greater than zero.",
                max_refundable_amount=total,
                already_refunded_amount=already_refunded,
                remaining_refundable_amount=remaining,
                applicable_policy=policy_label,
                required_next_action="Ask the customer for a valid positive refund amount.",
            )
        if req_amt < remaining and not policy.allow_partial_refunds:
            return EligibilityDecision(
                eligible=False,
                code="partial_refund_disallowed",
                reason="Partial refunds are disabled by current policy.",
                max_refundable_amount=total,
                already_refunded_amount=already_refunded,
                remaining_refundable_amount=remaining,
                applicable_policy=policy_label,
                required_next_action=f"Ask the customer to confirm a full refund of ₹{remaining}.",
            )
        if req_amt > remaining:
            return EligibilityDecision(
                eligible=False,
                code="amount_exceeds_refundable",
                reason=(
                    f"Requested amount ₹{req_amt} exceeds remaining refundable balance of ₹{remaining}."
                ),
                max_refundable_amount=total,
                already_refunded_amount=already_refunded,
                remaining_refundable_amount=remaining,
                applicable_policy=policy_label,
                required_next_action=f"Offer a refund up to ₹{remaining}.",
            )

    return EligibilityDecision(
        eligible=True,
        code="eligible",
        reason=(
            f"Order is eligible for refund up to ₹{remaining} "
            f"(₹{already_refunded} already refunded/pending)."
        ),
        max_refundable_amount=total,
        already_refunded_amount=already_refunded,
        remaining_refundable_amount=remaining,
        applicable_policy=policy_label,
        required_next_action="Ask the customer for explicit confirmation before creating the simulated refund request.",
    )
