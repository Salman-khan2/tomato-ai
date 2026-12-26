"""Unit tests for M1 provider selection (explicit models and model='auto')."""

from __future__ import annotations

import pytest

from app.providers.registry import ProviderRegistry
from app.routing.selector import ModelSelectionError, ProviderSelector
from tests.conftest import StubProvider


def _make_selector() -> ProviderSelector:
    registry = ProviderRegistry(
        {
            "openai": StubProvider("openai", "gpt-5.4-mini"),
            "gemini": StubProvider("gemini", "gemini-3.5-flash-lite"),
        }
    )
    return ProviderSelector(registry, fallback_provider="openai")


def test_auto_selects_team_default_openai():
    sel = _make_selector().select("auto", team_default_provider="openai")
    assert sel.provider.name == "openai"
    assert sel.resolved_model == "gpt-5.4-mini"
    assert sel.selection_reason == "team_default_provider"


def test_auto_selects_team_default_gemini():
    sel = _make_selector().select("auto", team_default_provider="gemini")
    assert sel.provider.name == "gemini"
    assert sel.resolved_model == "gemini-3.5-flash-lite"


def test_explicit_provider_prefix_strips_prefix():
    sel = _make_selector().select("gemini/gemini-2.5-flash", team_default_provider="openai")
    assert sel.provider.name == "gemini"
    assert sel.resolved_model == "gemini-2.5-flash"
    assert sel.selection_reason == "explicit_provider_prefix"


def test_unknown_model_raises():
    with pytest.raises(ModelSelectionError):
        _make_selector().select("llama-unknown", team_default_provider="openai")
