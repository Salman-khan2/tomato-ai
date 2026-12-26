"""Tests for API key generation, SHA-256 storage, metadata listing, and revocation."""

from __future__ import annotations

import hashlib

from sqlalchemy import select

from app.core.models import ApiKey


async def test_api_key_stored_as_sha256_and_never_exposed(cp_env):
    team_resp = await cp_env.client.post(
        "/api/teams",
        json={"name": "Catalog AI", "default_provider": "openai"},
    )
    assert team_resp.status_code == 201
    team = team_resp.json()
    team_id = team["id"]

    key_resp = await cp_env.client.post(
        f"/api/teams/{team_id}/keys",
        json={"name": "staging-worker"},
    )
    assert key_resp.status_code == 201
    created_key = key_resp.json()
    raw_key = created_key["api_key"]
    assert raw_key.startswith(created_key["key_prefix"])
    assert "key_hash" not in created_key

    # Verify DB stores only SHA-256 hash, never plaintext key.
    async with cp_env.db.session_factory() as session:
        record = (
            await session.execute(select(ApiKey).where(ApiKey.id == __import__("uuid").UUID(created_key["id"])))
        ).scalar_one()
        assert record.key_hash == hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
        assert record.key_hash != raw_key

    # Listing returns metadata ONLY.
    list_resp = await cp_env.client.get(f"/api/teams/{team_id}/keys")
    assert list_resp.status_code == 200
    keys = list_resp.json()
    assert len(keys) == 2
    for item in keys:
        assert "api_key" not in item
        assert "key_hash" not in item
        assert "key_prefix" in item

    # Revoke key and confirm is_active becomes False.
    revoke_resp = await cp_env.client.post(
        f"/api/teams/{team_id}/keys/{created_key['id']}/revoke"
    )
    assert revoke_resp.status_code == 200
    assert revoke_resp.json()["is_active"] is False
