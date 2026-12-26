"""Secure random API key generation and SHA-256 hashing."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass


@dataclass(frozen=True)
class GeneratedApiKey:
    """Represents a newly minted key. Only ``key_prefix`` and ``key_hash`` are persisted."""

    raw_key: str
    key_prefix: str
    key_hash: str


def hash_api_key(raw_key: str) -> str:
    """Return the SHA-256 hex digest of a raw API key."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def generate_api_key() -> GeneratedApiKey:
    """Generate a cryptographically secure Tomato team API key.

    Format: ``tmt_<8-hex-prefix>_<32-byte-urlsafe-secret>``
    The stored ``key_prefix`` is ``tmt_<8-hex-prefix>`` for safe identification in admin UIs.
    """
    prefix_token = secrets.token_hex(4)
    key_prefix = f"tmt_{prefix_token}"
    secret_part = secrets.token_urlsafe(32)
    raw_key = f"{key_prefix}_{secret_part}"
    return GeneratedApiKey(
        raw_key=raw_key,
        key_prefix=key_prefix,
        key_hash=hash_api_key(raw_key),
    )
