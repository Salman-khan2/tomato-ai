"""M2 routing policies for ordering provider candidates and controlling failover."""

from __future__ import annotations

import logging
from enum import Enum

from app.routing.circuit_breaker import CircuitSnapshot, CircuitState

logger = logging.getLogger(__name__)


class RoutingPolicy(str, Enum):
    DEFAULT = "default"
    BEST_QUALITY = "best_quality"
    COST_OPTIMIZED = "cost_optimized"
    LATENCY_OPTIMIZED = "latency_optimized"
    RELIABILITY_FIRST = "reliability_first"
    OPENAI_ONLY = "openai_only"
    GEMINI_ONLY = "gemini_only"


_POLICY_ALIASES: dict[str, RoutingPolicy] = {
    "default": RoutingPolicy.DEFAULT,
    "best_quality": RoutingPolicy.BEST_QUALITY,
    "quality": RoutingPolicy.BEST_QUALITY,
    "cost": RoutingPolicy.COST_OPTIMIZED,
    "cost_optimized": RoutingPolicy.COST_OPTIMIZED,
    "latency": RoutingPolicy.LATENCY_OPTIMIZED,
    "latency_optimized": RoutingPolicy.LATENCY_OPTIMIZED,
    "reliability": RoutingPolicy.RELIABILITY_FIRST,
    "reliability_first": RoutingPolicy.RELIABILITY_FIRST,
    "openai_only": RoutingPolicy.OPENAI_ONLY,
    "gemini_only": RoutingPolicy.GEMINI_ONLY,
}

# Static cost preference ordering (lower rank = preferred for cost_optimized).
# gemini/gemini-3.5-flash-lite (27.84 / 232.00 INR per 1M) is ranked ahead of
# openai/gpt-5.4-mini (69.60 / 417.60 INR per 1M).
_COST_RANK: dict[str, int] = {
    "gemini": 1,
    "openai": 2,
}

# Default quality scores (higher = better) used when ROUTING_QUALITY_SCORES is unset.
DEFAULT_QUALITY_SCORES: dict[str, float] = {
    "openai": 92.0,
    "gemini": 88.0,
    "gpt-5.4-mini": 93.0,
    "gpt-5-nano": 82.0,
    "gemini-3.5-flash-lite": 89.0,
    "gemini-2.5-flash-lite": 85.0,
}

SUPPORTED_POLICIES: tuple[str, ...] = tuple(policy.value for policy in RoutingPolicy)


def normalize_policy(raw_policy: str | None) -> RoutingPolicy:
    """Map policy strings (including aliases) to canonical RoutingPolicy."""
    if not raw_policy:
        return RoutingPolicy.DEFAULT
    normalized = raw_policy.strip().lower()
    if normalized in _POLICY_ALIASES:
        return _POLICY_ALIASES[normalized]
    logger.warning("Unknown routing policy '%s'; falling back to 'default'.", raw_policy)
    return RoutingPolicy.DEFAULT


def allows_fallback(policy: RoutingPolicy, *, global_fallback_enabled: bool) -> bool:
    """Pinned *_only policies never fail over to another provider."""
    if policy in (RoutingPolicy.OPENAI_ONLY, RoutingPolicy.GEMINI_ONLY):
        return False
    return global_fallback_enabled


def order_provider_names(
    available_names: list[str],
    *,
    policy: RoutingPolicy,
    team_default_provider: str,
    snapshots: dict[str, CircuitSnapshot] | None = None,
    quality_scores: dict[str, float] | None = None,
    provider_models: dict[str, str] | None = None,
) -> list[str]:
    """Return provider names ordered according to the active M2 routing policy."""
    if not available_names:
        return []

    default_name = team_default_provider.strip().lower()
    unique_names = list(dict.fromkeys(name.lower() for name in available_names))

    if policy == RoutingPolicy.OPENAI_ONLY:
        return ["openai"] if "openai" in unique_names else []

    if policy == RoutingPolicy.GEMINI_ONLY:
        return ["gemini"] if "gemini" in unique_names else []

    # Preserve deterministic base order: team default first, then remaining providers.
    base_order = sorted(unique_names, key=lambda n: (0 if n == default_name else 1, n))

    if policy == RoutingPolicy.DEFAULT:
        return base_order

    if policy == RoutingPolicy.BEST_QUALITY:
        scores = {**DEFAULT_QUALITY_SCORES, **(quality_scores or {})}
        models = provider_models or {}

        def _quality_score(name: str) -> float:
            model = models.get(name, "").strip().lower()
            if model and model in scores:
                return scores[model]
            return scores.get(name, 0.0)

        return sorted(
            base_order,
            key=lambda n: (-_quality_score(n), base_order.index(n)),
        )

    if policy == RoutingPolicy.COST_OPTIMIZED:
        return sorted(
            base_order,
            key=lambda n: (_COST_RANK.get(n, 99), base_order.index(n)),
        )

    if policy == RoutingPolicy.LATENCY_OPTIMIZED:
        snaps = snapshots or {}
        return sorted(
            base_order,
            key=lambda n: (
                0 if snaps.get(n) and snaps[n].latency_ema_ms is not None else 1,
                snaps[n].latency_ema_ms if (snaps.get(n) and snaps[n].latency_ema_ms is not None) else float("inf"),
                base_order.index(n),
            ),
        )

    if policy == RoutingPolicy.RELIABILITY_FIRST:
        snaps = snapshots or {}
        state_rank = {
            CircuitState.CLOSED: 0,
            CircuitState.HALF_OPEN: 1,
            CircuitState.OPEN: 2,
        }
        return sorted(
            base_order,
            key=lambda n: (
                state_rank.get(snaps[n].state, 0) if n in snaps else 0,
                snaps[n].failure_count if n in snaps else 0,
                base_order.index(n),
            ),
        )

    return base_order
