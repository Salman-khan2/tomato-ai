"""API key hashing and constant-time comparison helpers."""

from __future__ import annotations

import hashlib
import hmac
import secrets


def generate_api_key() -> tuple[str, str, str]:
    """Generate a cryptographically random Tomato team API key.

    Returns ``(raw_key, key_prefix, key_hash)``. Only ``key_prefix`` and ``key_hash``
    are persisted in PostgreSQL; ``raw_key`` is returned once to the caller.
    """
    key_prefix = f"tmt_{secrets.token_hex(4)}"
    raw_key = f"{key_prefix}_{secrets.token_urlsafe(32)}"
    return raw_key, key_prefix, hash_api_key(raw_key)


def hash_api_key(raw_key: str) -> str:
    """Return the SHA-256 hex digest for a raw API key."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def verify_key_hash(raw_key: str, stored_hash: str) -> bool:
    """Verify a raw API key against its stored SHA-256 hash in constant time."""
    candidate_hash = hash_api_key(raw_key)
    return hmac.compare_digest(candidate_hash, stored_hash)


def extract_bearer_token(authorization_header: str | None) -> str | None:
    """Parse an Authorization: Bearer <token> header strictly."""
    if not authorization_header:
        return None
    parts = authorization_header.strip().split(" ")
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None
