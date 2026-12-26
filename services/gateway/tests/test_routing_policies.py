"""Unit tests for M2 routing policy ordering and candidate chain generation."""

from __future__ import annotations

from app.providers.registry import ProviderRegistry
from app.routing.circuit_breaker import CircuitSnapshot, CircuitState
from app.routing.policies import RoutingPolicy, normalize_policy
from app.routing.selector import ProviderSelector
from tests.conftest import StubProvider


def _selector() -> ProviderSelector:
    return ProviderSelector(
        ProviderRegistry(
            {
                "openai": StubProvider("openai", "gpt-5.4-mini"),
                "gemini": StubProvider("gemini", "gemini-3.5-flash-lite"),
            }
        )
    )


def test_default_policy_prefers_team_default_with_fallback():
    policy, chain = _selector().build_candidate_chain(
        "auto",
        team_default_provider="openai",
        routing_policy="default",
    )
    assert policy == RoutingPolicy.DEFAULT
    assert [c.provider.name for c in chain] == ["openai", "gemini"]


def test_cost_optimized_prefers_gemini_first():
    policy, chain = _selector().build_candidate_chain(
        "auto",
        team_default_provider="openai",
        routing_policy="cost_optimized",
    )
    assert policy == RoutingPolicy.COST_OPTIMIZED
    assert [c.provider.name for c in chain] == ["gemini", "openai"]


def test_latency_optimized_uses_ema_stats():
    snapshots = {
        "openai": CircuitSnapshot("openai", CircuitState.CLOSED, 0, 0, latency_ema_ms=420.0),
        "gemini": CircuitSnapshot("gemini", CircuitState.CLOSED, 0, 0, latency_ema_ms=110.0),
    }
    policy, chain = _selector().build_candidate_chain(
        "auto",
        team_default_provider="openai",
        routing_policy="latency_optimized",
        snapshots=snapshots,
    )
    assert policy == RoutingPolicy.LATENCY_OPTIMIZED
    assert [c.provider.name for c in chain] == ["gemini", "openai"]


def test_reliability_first_avoids_open_circuit():
    snapshots = {
        "openai": CircuitSnapshot("openai", CircuitState.OPEN, 3, 25),
        "gemini": CircuitSnapshot("gemini", CircuitState.CLOSED, 0, 0),
    }
    policy, chain = _selector().build_candidate_chain(
        "auto",
        team_default_provider="openai",
        routing_policy="reliability_first",
        snapshots=snapshots,
    )
    assert policy == RoutingPolicy.RELIABILITY_FIRST
    assert [c.provider.name for c in chain] == ["gemini", "openai"]


def test_pinned_policies_do_not_include_other_provider():
    _, oa = _selector().build_candidate_chain("auto", team_default_provider="gemini", routing_policy="openai_only")
    _, gm = _selector().build_candidate_chain("auto", team_default_provider="openai", routing_policy="gemini_only")
    assert [c.provider.name for c in oa] == ["openai"]
    assert [c.provider.name for c in gm] == ["gemini"]


def test_unknown_policy_falls_back_to_default():
    assert normalize_policy("nonexistent_policy") == RoutingPolicy.DEFAULT


def test_explicit_model_keeps_primary_and_adds_fallback():
    _, chain = _selector().build_candidate_chain(
        "gpt-5.4-mini",
        team_default_provider="gemini",
        routing_policy="default",
    )
    assert chain[0].provider.name == "openai"
    assert chain[0].resolved_model == "gpt-5.4-mini"
    assert chain[1].provider.name == "gemini"
    assert chain[1].resolved_model == "gemini-3.5-flash-lite"


def test_best_quality_uses_default_and_configured_scores():
    # Default scores: gpt-5.4-mini (93) > gemini-3.5-flash-lite (89).
    policy, chain = _selector().build_candidate_chain(
        "auto",
        team_default_provider="gemini",
        routing_policy="best_quality",
    )
    assert policy == RoutingPolicy.BEST_QUALITY
    assert [c.provider.name for c in chain] == ["openai", "gemini"]

    # Custom quality score flips priority to gemini.
    custom_selector = ProviderSelector(
        ProviderRegistry(
            {
                "openai": StubProvider("openai", "gpt-5.4-mini"),
                "gemini": StubProvider("gemini", "gemini-3.5-flash-lite"),
            }
        ),
        quality_scores={"gemini-3.5-flash-lite": 99.0, "gpt-5.4-mini": 80.0},
    )
    _, custom_chain = custom_selector.build_candidate_chain(
        "auto",
        team_default_provider="openai",
        routing_policy="quality",
    )
    assert [c.provider.name for c in custom_chain] == ["gemini", "openai"]
