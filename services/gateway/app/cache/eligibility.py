"""Conservative cache eligibility, PII exclusion, and request compatibility rules (M4)."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

# Conservative regex detectors for unredacted sensitive PII / credentials.
_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("phone", re.compile(r"(?:\+?\d[\d\s\-().]{8,}\d)")),
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("aadhaar", re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}\b")),
    ("pan", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
    ("card_like", re.compile(r"\b(?:\d[\s-]?){13,19}\b")),
    ("api_key", re.compile(r"(sk-[A-Za-z0-9\-_]{10,}|tmt_[a-f0-9]{8}_[A-Za-z0-9\-_]+|AIza[0-9A-Za-z\-_]{20,})")),
    ("bearer", re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)),
    ("secret_assign", re.compile(r"(password|secret|api[_-]?key)\s*[:=]\s*\S+", re.IGNORECASE)),
)


@dataclass(frozen=True)
class EligibilityResult:
    eligible: bool
    reason: str
    prompt_text: str | None = None
    request_fingerprint: str | None = None
    generation_config: dict[str, Any] | None = None


def detect_sensitive_pii(text: str) -> str | None:
    """Return the first matched sensitive pattern label, or None if clean."""
    for label, pattern in _PII_PATTERNS:
        if pattern.search(text):
            return label
    return None


def _extract_message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    return ""


def _compute_fingerprint(
    *,
    requested_model: str,
    generation_config: dict[str, Any],
    system_messages: list[str],
    prompt_version: str | None,
) -> str:
    canonical = json.dumps(
        {
            "model": requested_model.strip().lower(),
            "generation_config": generation_config,
            "system_messages": system_messages,
            "prompt_version": prompt_version,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def evaluate_request_eligibility(
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    prompt_version: str | None = None,
    max_temperature: float = 1.0,
) -> EligibilityResult:
    """Decide strictly whether a chat completion request may use semantic caching."""
    hdrs = {k.lower(): v for k, v in (headers or {}).items()}
    if hdrs.get("x-tomato-no-cache", "").strip().lower() in ("true", "1", "yes"):
        return EligibilityResult(False, "header_no_cache")

    cache_control = hdrs.get("cache-control", "").lower()
    if "no-store" in cache_control or "no-cache" in cache_control:
        return EligibilityResult(False, "cache_control_bypass")

    # Never cache tool/function calling requests.
    if payload.get("tools") or payload.get("tool_choice") or payload.get("functions"):
        return EligibilityResult(False, "tool_call_request")

    # Reject non-deterministic or unsupported generation parameters conservatively.
    n = payload.get("n")
    if n is not None and n != 1:
        return EligibilityResult(False, "multiple_choices_unsupported")

    temperature = payload.get("temperature")
    if temperature is not None and float(temperature) > max_temperature:
        return EligibilityResult(False, "high_temperature_non_deterministic")

    if payload.get("logprobs") or payload.get("response_format"):
        return EligibilityResult(False, "unsupported_generation_setting")

    messages = payload.get("messages") or []
    system_messages: list[str] = []
    user_texts: list[str] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role", "")
        text = _extract_message_text(msg.get("content"))
        if role in ("tool", "function") or msg.get("tool_calls"):
            return EligibilityResult(False, "tool_history_present")
        if text:
            pii_kind = detect_sensitive_pii(text)
            if pii_kind is not None:
                return EligibilityResult(False, f"pii_detected:{pii_kind}")
        if role in ("system", "developer"):
            system_messages.append(text.strip())
        elif role == "user":
            user_texts.append(text.strip())
        elif role == "assistant":
            # Multi-turn assistant conversations are context-dependent; skip conservatively.
            return EligibilityResult(False, "multi_turn_conversation")

    combined_prompt = "\n".join(t for t in user_texts if t).strip()
    if not combined_prompt:
        return EligibilityResult(False, "empty_user_prompt")

    generation_config = {
        "temperature": round(float(temperature), 3) if temperature is not None else None,
        "max_tokens": payload.get("max_tokens"),
        "top_p": round(float(payload["top_p"]), 3) if payload.get("top_p") is not None else None,
        "stop": payload.get("stop"),
        "prompt_version": prompt_version,
    }
    fingerprint = _compute_fingerprint(
        requested_model=str(payload.get("model") or "auto"),
        generation_config=generation_config,
        system_messages=system_messages,
        prompt_version=prompt_version,
    )
    return EligibilityResult(
        eligible=True,
        reason="eligible",
        prompt_text=combined_prompt,
        request_fingerprint=fingerprint,
        generation_config=generation_config,
    )


def is_response_cacheable(
    response: dict[str, Any] | None,
    *,
    headers: dict[str, str] | None = None,
) -> tuple[bool, str]:
    """Verify a completed provider response is safe to store in semantic cache."""
    if not isinstance(response, dict):
        return False, "invalid_response"

    hdrs = {k.lower(): v for k, v in (headers or {}).items()}
    if hdrs.get("x-tomato-cacheable", "").strip().lower() in ("false", "0", "no"):
        return False, "marked_non_cacheable"

    choices = response.get("choices") or []
    if not choices:
        return False, "empty_choices"

    first = choices[0]
    if not isinstance(first, dict):
        return False, "invalid_choice"

    finish_reason = first.get("finish_reason")
    if finish_reason not in ("stop", "length", None):
        return False, f"finish_reason:{finish_reason}"

    message = first.get("message") or {}
    if message.get("tool_calls"):
        return False, "response_contains_tool_calls"

    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        return False, "empty_response_content"

    if detect_sensitive_pii(content) is not None:
        return False, "response_contains_pii"

    return True, "cacheable"
