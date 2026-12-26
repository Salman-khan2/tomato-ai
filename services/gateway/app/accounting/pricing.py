"""Centralized, configurable provider/model INR pricing registry (M3).

Default rates below are derived using exact Decimal arithmetic from published
USD per-1M-token rates converted at ``USD_INR_FX_RATE = 92.80`` (Dec 2026 spot).
Operators may override via ``MODEL_PRICING_JSON`` in the environment.

Unknown/unconfigured models ALWAYS return ``pricing_status="unconfigured"`` (never
a silent fallback price), and budget-enabled requests reject them with HTTP 503.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

logger = logging.getLogger(__name__)

_ONE_MILLION = Decimal("1000000")
_QUANTIZE_INR = Decimal("0.000001")

# Documented reference FX rate (December 2026 USD->INR spot ~92.70-92.94).
DEFAULT_USD_TO_INR_RATE = Decimal("92.80")

# Exact Decimal values = published USD per 1M tokens * 92.80 (ROUND_HALF_UP to 0.01 INR).
# - openai/gpt-5.4-mini: $0.75 in / $4.50 out (OpenAI API; non-deprecated replacement for gpt-4o-mini)
# - openai/gpt-5-nano: $0.05 in / $0.40 out (OpenAI API; economical non-deprecated tier)
# - gemini/gemini-3.5-flash-lite: $0.30 in / $2.50 out (Google AI Studio / Vertex AI)
# - gemini/gemini-2.5-flash-lite: $0.10 in / $0.40 out (Google AI Studio; non-deprecated)
# NOTE: gpt-4o-mini and gpt-4.1-mini are deprecated by OpenAI; gemini-2.0-flash was shut down on 2026-06-01.
DEFAULT_MODEL_PRICING_JSON = json.dumps(
    {
        "openai/gpt-5.4-mini": {
            "input_per_1m_inr": "69.60",
            "output_per_1m_inr": "417.60",
            "source": "openai_api_usd_0.75_4.50_fx_92.80_2026-12",
            "verified": True,
        },
        "openai/gpt-5-nano": {
            "input_per_1m_inr": "4.64",
            "output_per_1m_inr": "37.12",
            "source": "openai_api_usd_0.05_0.40_fx_92.80_2026-12",
            "verified": True,
        },
        "gemini/gemini-3.5-flash-lite": {
            "input_per_1m_inr": "27.84",
            "output_per_1m_inr": "232.00",
            "source": "google_gemini_api_usd_0.30_2.50_fx_92.80_2026-12",
            "verified": True,
        },
        "gemini/gemini-2.5-flash-lite": {
            "input_per_1m_inr": "9.28",
            "output_per_1m_inr": "37.12",
            "source": "google_gemini_api_usd_0.10_0.40_fx_92.80_2026-12",
            "verified": True,
        },
    },
    separators=(",", ":"),
)


@dataclass(frozen=True)
class ModelPricing:
    input_per_1m_inr: Decimal
    output_per_1m_inr: Decimal
    source: str = "env_config"
    verified: bool = False


@dataclass(frozen=True)
class CostCalculation:
    cost_inr: Decimal
    pricing_status: str  # "configured" | "unconfigured" | "requires_confirmation"
    pricing_source: str | None = None
    verified: bool = False


class PricingRegistry:
    """Computes INR costs strictly from explicitly configured model pricing."""

    def __init__(self, entries: dict[str, ModelPricing] | None = None) -> None:
        self._entries: dict[str, ModelPricing] = {
            k.strip().lower(): v for k, v in (entries or {}).items()
        }

    @classmethod
    def from_json(cls, raw_json: str | None) -> PricingRegistry:
        if not raw_json or not raw_json.strip():
            return cls({})

        cleaned = raw_json.strip()
        # Handle accidental wrapping single quotes passed literally by Docker Compose env_file.
        if len(cleaned) >= 2 and cleaned[0] == "'" and cleaned[-1] == "'":
            cleaned = cleaned[1:-1].strip()

        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            logger.error("Invalid MODEL_PRICING_JSON syntax: %s", exc.msg)
            return cls({})

        if not isinstance(parsed, dict):
            logger.error("MODEL_PRICING_JSON must be a JSON object keyed by model name.")
            return cls({})

        entries: dict[str, ModelPricing] = {}
        for key, value in parsed.items():
            if not isinstance(value, dict):
                continue
            try:
                input_price = Decimal(str(value["input_per_1m_inr"]))
                output_price = Decimal(str(value["output_per_1m_inr"]))
            except (KeyError, InvalidOperation, ValueError):
                logger.warning("Skipping invalid pricing entry for '%s'.", key)
                continue
            if input_price < 0 or output_price < 0:
                logger.warning("Skipping negative pricing entry for '%s'.", key)
                continue
            entries[key.strip().lower()] = ModelPricing(
                input_per_1m_inr=input_price,
                output_per_1m_inr=output_price,
                source=str(value.get("source") or "env_config"),
                verified=bool(value.get("verified", False)),
            )
        return cls(entries)

    def lookup(self, provider: str, model: str) -> ModelPricing | None:
        p = provider.strip().lower()
        m = model.strip().lower()
        # Lookup order: provider/model -> exact model -> provider default wildcard
        for candidate in (f"{p}/{m}", m, f"{p}/*"):
            if candidate in self._entries:
                return self._entries[candidate]
        return None

    def calculate_cost(
        self,
        *,
        provider: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
    ) -> CostCalculation:
        pricing = self.lookup(provider, model)
        if pricing is None:
            return CostCalculation(
                cost_inr=Decimal("0.000000"),
                pricing_status="unconfigured",
                pricing_source=None,
                verified=False,
            )

        raw_cost = (
            Decimal(max(0, input_tokens)) * pricing.input_per_1m_inr
            + Decimal(max(0, output_tokens)) * pricing.output_per_1m_inr
        ) / _ONE_MILLION
        cost = raw_cost.quantize(_QUANTIZE_INR, rounding=ROUND_HALF_UP)
        status = "configured" if pricing.verified else "requires_confirmation"
        return CostCalculation(
            cost_inr=cost,
            pricing_status=status,
            pricing_source=pricing.source,
            verified=pricing.verified,
        )

    def all_entries(self) -> dict[str, dict[str, object]]:
        """Return safe serializable metadata for all configured pricing entries."""
        return {
            key: {
                "input_per_1m_inr": str(val.input_per_1m_inr),
                "output_per_1m_inr": str(val.output_per_1m_inr),
                "source": val.source,
                "verified": val.verified,
            }
            for key, val in self._entries.items()
        }
