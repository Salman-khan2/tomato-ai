"""Unit tests for centralized INR pricing and token usage accounting (M3)."""

from __future__ import annotations

import json
from decimal import Decimal

from app.accounting.pricing import PricingRegistry
from app.accounting.tokens import (
    build_estimated_stream_usage,
    estimate_request_tokens,
    extract_provider_usage,
)


def test_pricing_registry_calculates_inr_cost_accurately():
    raw = json.dumps(
        {
            "openai/gpt-5.4-mini": {
                "input_per_1m_inr": "12.00",
                "output_per_1m_inr": "48.00",
                "source": "test_fixture",
                "verified": True,
            },
            "gemini/gemini-3.5-flash-lite": {
                "input_per_1m_inr": "8.00",
                "output_per_1m_inr": "32.00",
                "source": "unverified_fixture",
                "verified": False,
            },
        }
    )
    registry = PricingRegistry.from_json(raw)

    # 1000 input @ 12/1M = 0.012, 500 output @ 48/1M = 0.024 -> 0.036
    oa = registry.calculate_cost(
        provider="openai",
        model="gpt-5.4-mini",
        input_tokens=1000,
        output_tokens=500,
    )
    assert oa.cost_inr == Decimal("0.036000")
    assert oa.pricing_status == "configured"
    assert oa.verified is True

    gm = registry.calculate_cost(
        provider="gemini",
        model="gemini-3.5-flash-lite",
        input_tokens=1000,
        output_tokens=500,
    )
    assert gm.cost_inr == Decimal("0.024000")
    assert gm.pricing_status == "requires_confirmation"
    assert gm.verified is False


def test_pricing_registry_handles_unconfigured_and_malformed_json():
    registry = PricingRegistry.from_json("{not valid json")
    cost = registry.calculate_cost(
        provider="openai",
        model="unknown-model",
        input_tokens=1000,
        output_tokens=1000,
    )
    assert cost.cost_inr == Decimal("0.000000")
    assert cost.pricing_status == "unconfigured"
    assert cost.verified is False


def test_token_extraction_distinguishes_provider_vs_estimated():
    actual = extract_provider_usage(
        {"usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}}
    )
    assert actual is not None
    assert actual.input_tokens == 120
    assert actual.output_tokens == 30
    assert actual.total_tokens == 150
    assert actual.usage_source == "provider"

    assert extract_provider_usage({"choices": []}) is None

    est = build_estimated_stream_usage(
        {"messages": [{"role": "user", "content": "hello world"}]},
        "streamed response text",
    )
    assert est.usage_source == "estimated"
    assert est.input_tokens > 0
    assert est.output_tokens > 0
    assert est.total_tokens == est.input_tokens + est.output_tokens

    in_est, out_est = estimate_request_tokens(
        {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 64}
    )
    assert in_est > 0
    assert out_est == 64
