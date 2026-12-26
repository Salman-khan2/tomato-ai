"""Tests for Bearer API key authentication and rejection paths."""

from __future__ import annotations

from tests.conftest import seed_team_and_key


async def test_missing_auth_header_rejected(gateway_env):
    resp = await gateway_env.client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 401
    assert resp.json()["error"]["type"] == "authentication_error"


async def test_malformed_auth_header_rejected(gateway_env):
    resp = await gateway_env.client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Basic dXNlcjpwYXNz"},
        json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 401


async def test_invalid_api_key_rejected(gateway_env):
    resp = await gateway_env.client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer tmt_00000000_does_not_exist"},
        json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "invalid_api_key"


async def test_revoked_api_key_rejected(gateway_env):
    raw_key = "tmt_11112222_revoked_secret_token_value"
    async with gateway_env.db.session_factory() as session:
        await seed_team_and_key(session, slug="revoked-team", raw_key=raw_key, is_active=False)

    resp = await gateway_env.client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 401


async def test_inactive_team_rejected(gateway_env):
    raw_key = "tmt_33334444_inactive_team_token_value"
    async with gateway_env.db.session_factory() as session:
        await seed_team_and_key(
            session,
            slug="paused-team",
            raw_key=raw_key,
            is_active=True,
            team_status="suspended",
        )

    resp = await gateway_env.client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "team_inactive"


async def test_valid_api_key_authenticates_and_routes(gateway_env):
    raw_key = "tmt_aaaabbbb_valid_secret_token_value"
    async with gateway_env.db.session_factory() as session:
        await seed_team_and_key(session, slug="valid-team", raw_key=raw_key, default_provider="openai")

    resp = await gateway_env.client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {raw_key}"},
        json={"model": "auto", "messages": [{"role": "user", "content": "hello"}]},
    )
    assert resp.status_code == 200
    assert resp.headers["X-Tomato-Provider"] == "openai"
