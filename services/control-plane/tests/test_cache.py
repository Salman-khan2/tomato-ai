"""Tests for Control Plane semantic cache configuration, metrics, and invalidation (M4)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from app.core.models import SemanticCacheEntry


async def test_cache_config_entries_and_invalidation(cp_env):
    team = (await cp_env.client.post("/api/teams", json={"name": "Cache Ops"})).json()
    team_id = team["id"]

    # Update cache config.
    upd = await cp_env.client.put(
        f"/api/teams/{team_id}/cache/config",
        json={"cache_enabled": True, "cache_similarity_threshold": 0.95, "cache_ttl_seconds": 600},
    )
    assert upd.status_code == 200
    assert upd.json()["cache_similarity_threshold"] == 0.95
    assert upd.json()["cache_ttl_seconds"] == 600

    # Insert one active and one expired entry.
    active_id = uuid.uuid4()
    expired_id = uuid.uuid4()
    now = datetime.now(timezone.utc)
    async with cp_env.db.session_factory() as session:
        session.add_all(
            [
                SemanticCacheEntry(
                    id=active_id,
                    team_id=uuid.UUID(team_id),
                    cache_key=f"ck-{active_id.hex}",
                    embedding=[1.0, 0.0],
                    embedding_model="stub-v1",
                    embedding_dim=2,
                    request_fingerprint="fp-active",
                    model="gpt-5.4-mini",
                    generation_config={},
                    cached_response={"choices": [{"message": {"role": "assistant", "content": "ok"}}]},
                    cache_metadata={"estimated_cost_inr": "0.02"},
                    expires_at=now + timedelta(minutes=10),
                ),
                SemanticCacheEntry(
                    id=expired_id,
                    team_id=uuid.UUID(team_id),
                    cache_key=f"ck-{expired_id.hex}",
                    embedding=[0.0, 1.0],
                    embedding_model="stub-v1",
                    embedding_dim=2,
                    request_fingerprint="fp-expired",
                    model="gpt-5.4-mini",
                    generation_config={},
                    cached_response={"choices": [{"message": {"role": "assistant", "content": "old"}}]},
                    cache_metadata={},
                    expires_at=now - timedelta(minutes=10),
                ),
            ]
        )
        await session.commit()

    # Listing entries never exposes embedding vectors or cached_response raw payloads.
    entries = (await cp_env.client.get(f"/api/teams/{team_id}/cache/entries")).json()
    assert len(entries) == 2
    for e in entries:
        assert "embedding" not in e
        assert "cached_response" not in e

    # Cleanup removes only expired entry.
    cleaned = (await cp_env.client.post("/api/cache/cleanup")).json()
    assert cleaned["deleted_count"] == 1

    # Single-entry invalidation removes remaining active entry.
    del_one = (await cp_env.client.delete(f"/api/teams/{team_id}/cache/{active_id}")).json()
    assert del_one["deleted_count"] == 1

    summary = (await cp_env.client.get("/api/teams/cache/summary")).json()
    assert len(summary) == 1
    assert summary[0]["active_entries"] == 0
