"""PII & credential detection and placeholder-preserving redaction (M5).

Never logs or persists raw redacted values. Safe restoration only restores
non-secret contact placeholders (``EMAIL``, ``PHONE_IN``) when a team explicitly
opts in; high-risk secrets/identifiers (``API_KEY``, ``CARD``, ``SSN``, ``AADHAAR``,
``PAN``) are NEVER restored into model responses.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Only these non-secret labels may ever be restored if a team explicitly enables it.
_RESTORABLE_LABELS = frozenset({"EMAIL", "PHONE_IN"})

_API_KEY_RE = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9\-._~+/]{16,}=*|"
    r"sk-[A-Za-z0-9\-_]{16,}|"
    r"tmt_[a-f0-9]{8}_[A-Za-z0-9\-_]{10,}|"
    r"AIza[0-9A-Za-z\-_]{25,}|"
    r"ghp_[A-Za-z0-9]{20,})"
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SSN_RE = re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")
_PAN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
# Card-like candidate: 13–19 digits with optional single spaces/hyphens (validated with Luhn).
_CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
# Indian Aadhaar: 12 digits starting with 2–9 (4-4-4 grouped or contiguous).
_AADHAAR_RE = re.compile(r"(?<!\d)[2-9]\d{3}[\s-]?\d{4}[\s-]?\d{4}(?!\d)")
# Indian mobile number: optional +91 / 0 prefix followed by [6-9] + 9 digits.
_PHONE_IN_RE = re.compile(r"(?<!\d)(?:\+91[\s-]?|91[\s-]|0)?[6-9]\d{9}(?!\d)")


def _passes_luhn(digits: str) -> bool:
    """Validate credit/debit card-like digit sequences using the Luhn checksum."""
    if not (13 <= len(digits) <= 19) or not digits.isdigit():
        return False
    total = 0
    reverse_digits = digits[::-1]
    for idx, ch in enumerate(reverse_digits):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


@dataclass
class RedactionVault:
    """Request-scoped in-memory map of placeholder -> original value (never persisted)."""

    placeholder_to_value: dict[str, str] = field(default_factory=dict)
    value_to_placeholder: dict[str, str] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)

    @property
    def found_pii(self) -> bool:
        return bool(self.counts)

    @property
    def total_redactions(self) -> int:
        return sum(self.counts.values())

    def summary(self) -> str:
        if not self.counts:
            return ""
        parts = [f"{count} {label.lower()}" for label, count in sorted(self.counts.items())]
        return "Redacted " + ", ".join(parts)

    def placeholder_for(self, label: str, raw_value: str) -> str:
        existing = self.value_to_placeholder.get(raw_value)
        if existing is not None:
            return existing
        index = self.counts.get(label, 0) + 1
        self.counts[label] = index
        placeholder = f"[{label}_{index}]"
        self.placeholder_to_value[placeholder] = raw_value
        self.value_to_placeholder[raw_value] = placeholder
        return placeholder


def redact_text(text: str, vault: RedactionVault | None = None) -> tuple[str, RedactionVault]:
    """Detect and replace PII/credentials with context-preserving placeholders."""
    active_vault = vault if vault is not None else RedactionVault()
    if not text:
        return text, active_vault

    def _replace_with(label: str):
        def _sub(match: re.Match[str]) -> str:
            return active_vault.placeholder_for(label, match.group(0))

        return _sub

    def _replace_card(match: re.Match[str]) -> str:
        raw = match.group(0)
        digits = re.sub(r"[\s-]", "", raw)
        if not _passes_luhn(digits):
            return raw
        return active_vault.placeholder_for("CARD", raw)

    def _replace_aadhaar(match: re.Match[str]) -> str:
        raw = match.group(0)
        # Use match.string (not original text) so offsets stay accurate after prior substitutions.
        src = match.string
        start, end = match.span()
        before = src[start - 1] if start > 0 else " "
        after = src[end] if end < len(src) else " "
        if before.isalpha() or after.isalpha():
            return raw
        return active_vault.placeholder_for("AADHAAR", raw)

    def _replace_phone(match: re.Match[str]) -> str:
        raw = match.group(0)
        # Ignore strings attached to letters/underscores (e.g. order IDs like ORD9876543210).
        src = match.string
        start, end = match.span()
        before = src[start - 1] if start > 0 else " "
        after = src[end] if end < len(src) else " "
        if before.isalpha() or before == "_" or after.isalpha():
            return raw
        return active_vault.placeholder_for("PHONE_IN", raw)

    # Ordering matters: secrets & cards before Aadhaar/phone so substrings are not misclassified.
    out = _API_KEY_RE.sub(_replace_with("API_KEY"), text)
    out = _EMAIL_RE.sub(_replace_with("EMAIL"), out)
    out = _SSN_RE.sub(_replace_with("SSN"), out)
    out = _PAN_RE.sub(_replace_with("PAN"), out)
    out = _CARD_RE.sub(_replace_card, out)
    out = _AADHAAR_RE.sub(_replace_aadhaar, out)
    out = _PHONE_IN_RE.sub(_replace_phone, out)
    return out, active_vault


def restore_safe_placeholders(text: str, vault: RedactionVault) -> str:
    """Restore ONLY non-secret contact placeholders (EMAIL, PHONE_IN) when opted in."""
    if not text or not vault.placeholder_to_value:
        return text
    out = text
    for placeholder, raw_value in vault.placeholder_to_value.items():
        label = placeholder.strip("[]").rsplit("_", 1)[0]
        if label in _RESTORABLE_LABELS:
            out = out.replace(placeholder, raw_value)
    return out
