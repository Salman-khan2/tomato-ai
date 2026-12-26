"""M1 provider selection logic (isolated so M2 routing policies can extend it)."""

from __future__ import annotations

from dataclasses import dataclass

from app.providers.base import LLMProvider
from app.providers.registry import ProviderRegistry
from app.routing.circuit_breaker import CircuitSnapshot
from app.routing.policies import RoutingPolicy, normalize_policy, order_provider_names


class ModelSelectionError(Exception):
    """Raised when a requested model cannot be mapped to a supported provider."""

    def __init__(self, message: str, *, code: str = "unsupported_model") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass(frozen=True)
class SelectionResult:
    """Resolved provider adapter and normalized upstream model name."""

    provider: LLMProvider
    resolved_model: str
    selection_reason: str


def _strip_provider_prefix(model: str, provider_name: str) -> str:
    prefix = f"{provider_name}/"
    if model.lower().startswith(prefix):
        return model[len(prefix) :].strip()
    return model.strip()


class ProviderSelector:
    """Selects an LLM provider for explicit models and model='auto'.

    M1 policy:
    - ``model="auto"`` selects the authenticated team's ``default_provider`` and its
      configured model name.
    - Explicit provider-prefixed models (``openai/<model>``, ``gemini/<model>``) or
      known model prefixes route directly to the matching provider adapter.
    """

    def __init__(
        self,
        registry: ProviderRegistry,
        fallback_provider: str = "openai",
        *,
        quality_scores: dict[str, float] | None = None,
    ) -> None:
        self._registry = registry
        self._fallback_provider = fallback_provider
        self._quality_scores = quality_scores

    def select(self, requested_model: str, *, team_default_provider: str | None) -> SelectionResult:
        model = requested_model.strip()
        if not model:
            raise ModelSelectionError("Model name must not be empty.")

        if model.lower() == "auto":
            target_name = (team_default_provider or self._fallback_provider).strip().lower()
            provider = self._registry.get(target_name)
            if provider is None:
                raise ModelSelectionError(
                    f"Team default provider '{target_name}' is not registered.",
                    code="unknown_default_provider",
                )
            return SelectionResult(
                provider=provider,
                resolved_model=provider.default_model,
                selection_reason="team_default_provider",
            )

        # Explicit provider prefix takes precedence (e.g. "gemini/gemini-3.5-flash-lite").
        for name, provider in self._registry.all().items():
            if model.lower().startswith(f"{name}/"):
                stripped = _strip_provider_prefix(model, name)
                if not stripped:
                    raise ModelSelectionError(f"Missing model name after '{name}/' prefix.")
                return SelectionResult(
                    provider=provider,
                    resolved_model=stripped,
                    selection_reason="explicit_provider_prefix",
                )

        # Match configured model name or known model family prefix.
        for provider in self._registry.all().values():
            if provider.supports_model(model):
                return SelectionResult(
                    provider=provider,
                    resolved_model=model,
                    selection_reason="explicit_model",
                )

        raise ModelSelectionError(
            f"Unsupported model '{model}'. Use a configured OpenAI/Gemini model or 'auto'."
        )

    def build_candidate_chain(
        self,
        requested_model: str,
        *,
        team_default_provider: str | None,
        routing_policy: str | None = None,
        snapshots: dict[str, CircuitSnapshot] | None = None,
    ) -> tuple[RoutingPolicy, list[SelectionResult]]:
        """Build an ordered provider candidate chain applying M2 routing policy."""
        policy = normalize_policy(routing_policy)
        model = requested_model.strip()
        if not model:
            raise ModelSelectionError("Model name must not be empty.")

        all_providers = self._registry.all()
        fallback_default = (team_default_provider or self._fallback_provider).strip().lower()

        if model.lower() == "auto":
            provider_models = {name: p.default_model for name, p in all_providers.items()}
            ordered_names = order_provider_names(
                list(all_providers.keys()),
                policy=policy,
                team_default_provider=fallback_default,
                snapshots=snapshots,
                quality_scores=self._quality_scores,
                provider_models=provider_models,
            )
            if not ordered_names:
                raise ModelSelectionError(
                    f"No registered providers satisfy routing policy '{policy.value}'.",
                    code="no_matching_provider",
                )
            chain = [
                SelectionResult(
                    provider=all_providers[name],
                    resolved_model=all_providers[name].default_model,
                    selection_reason=(
                        "team_default_provider"
                        if policy == RoutingPolicy.DEFAULT and name == fallback_default
                        else f"policy:{policy.value}"
                    ),
                )
                for name in ordered_names
            ]
            return policy, chain

        # Explicit model or provider/model: keep requested target first, then policy-ordered fallbacks.
        primary = self.select(model, team_default_provider=fallback_default)
        other_names = [name for name in all_providers if name != primary.provider.name]
        provider_models = {name: all_providers[name].default_model for name in other_names}
        fallback_order = order_provider_names(
            other_names,
            policy=policy if policy not in (RoutingPolicy.OPENAI_ONLY, RoutingPolicy.GEMINI_ONLY) else RoutingPolicy.DEFAULT,
            team_default_provider=fallback_default,
            snapshots=snapshots,
            quality_scores=self._quality_scores,
            provider_models=provider_models,
        )
        chain = [primary]
        for name in fallback_order:
            provider = all_providers[name]
            chain.append(
                SelectionResult(
                    provider=provider,
                    resolved_model=provider.default_model,
                    selection_reason=f"fallback:{policy.value}",
                )
            )
        return policy, chain
