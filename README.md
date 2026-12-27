# Tomato AI Platform

An internal, OpenAI-compatible LLM gateway and control plane for **40 product teams**.

> **Current Status:** All mandatory milestones **M1–M8** are implemented and tested locally, with a zero-cost Render Blueprint (`render.yaml`) and secure server-side Refund Agent proxy. See **[ARCHITECTURE.md](./ARCHITECTURE.md)** for the full technical design, Mermaid diagrams, implementation maturity matrix, and known limitations.

---

## Architecture

For detailed component architecture, Mermaid sequence/flow diagrams, database schema, security boundaries, and trade-offs, read **[ARCHITECTURE.md](./ARCHITECTURE.md)**.

```text
Browser / Admin UI (:3000)
  ├── /api/demo-auth/* & /api/refund-agent/[...path] ──(X-Service-Token)──► Refund Agent (:8002)
  ├── Direct API ──────────────────────────────────────────────────────────► Control Plane (:8001)
  └── Health / Status ─────────────────────────────────────────────────────► Gateway (:8000)

Product Teams / Refund Agent / Control Plane Evals
  └── Bearer API Key ──► Gateway (:8000) ──► OpenAI / Google Gemini
                              ├──► PostgreSQL 16 + pgvector (private)
                              └──► Redis 7 / Key Value (RL, CB, Streams — private)
                                        └──► Trace Worker ──► PostgreSQL
```

### Service & API Documentation Links

| Surface | Local Development URL | Render Deployment URL Pattern |
| --- | --- | --- |
| **Frontend Admin Dashboard** | `http://localhost:3000` | `https://<your-frontend>.onrender.com` |
| **Gateway Swagger UI (OpenAPI)** | `http://localhost:8000/docs` | `https://<your-gateway>.onrender.com/docs` |
| **Control Plane Swagger UI** | `http://localhost:8001/docs` | `https://<your-control-plane>.onrender.com/docs` |
| **Refund Agent Swagger UI** | `http://localhost:8002/docs` | `https://<your-refund-agent>.onrender.com/docs` |

> Replace `<your-*.onrender.com>` with the exact URLs assigned to your services in the Render Dashboard (see [docs/RENDER_DEPLOYMENT.md](./docs/RENDER_DEPLOYMENT.md)).

### Repository Structure

```text
TomatoAI/
├── services/
│   ├── gateway/            # FastAPI LLM gateway (M1–M7 pipeline, /v1/chat/completions)
│   │   ├── app/
│   │   │   ├── api/        # chat, health, flag-gated eval_hooks
│   │   │   ├── core/       # config, database, redis_client, models, schemas, security, logging
│   │   │   ├── providers/  # LLMProvider interface, OpenAI & Gemini adapters
│   │   │   ├── middleware/ # Bearer SHA-256 auth, Redis Lua RPM rate limiter
│   │   │   ├── routing/    # Policy engine, retries, failover, Redis circuit breaker
│   │   │   ├── cache/      # Embeddings, eligibility, pgvector store, SSE replay
│   │   │   ├── guardrails/ # PII redaction, blocked topics, injection, JSON schema repair
│   │   │   ├── accounting/ # Pricing registry, token usage, atomic budget reservations
│   │   │   ├── prompts/    # Safe {{var}} template resolver
│   │   │   └── observability/ # Non-blocking Redis Streams trace producer
│   │   ├── tests/
│   │   └── Dockerfile
│   ├── control-plane/      # FastAPI admin, analytics & evaluation runner (:8001)
│   │   ├── app/            # teams, api_keys, policies, budgets, cache, guardrails, prompts, evaluations, observability
│   │   ├── tests/
│   │   └── Dockerfile
│   ├── workers/
│   │   ├── trace_worker/   # Async Redis Streams -> PostgreSQL worker
│   │   └── eval_runner/    # Reserved (evals currently execute inside Control Plane)
│   └── refund-agent/       # Gateway-only M8 reference agent (:8002, zero provider SDKs)
│       ├── app/            # policy, service, agent, seed, prompt_template, eval_dataset
│       ├── tools/          # Explicit allowlist of 5 Pydantic-validated tools
│       └── Dockerfile
├── frontend/               # Next.js 15.5.31 + TypeScript + Tailwind + server-side proxy
├── database/               # alembic.ini, Dockerfile.migrate, 0001–0007 migrations, pgvector init
├── tests/integration/      # End-to-end M1–M8 & PG/pgvector integration tests
├── docs/RENDER_DEPLOYMENT.md
├── docker-compose.yml
├── render.yaml
├── .env.example
├── .gitignore
├── ARCHITECTURE.md
└── README.md
```

---

## Technology Stack

- **Backend:** Python 3.12 (Docker image), FastAPI, Pydantic v2, SQLAlchemy 2.x async, PostgreSQL (`pgvector/pgvector:pg16`), Alembic, Redis 7, OpenAI Python SDK, Google Gemini OpenAI-compatible API
- **Frontend:** Next.js `15.5.31` (patched 15.x), TypeScript, Tailwind CSS, Lucide React, Recharts (installed for future milestones)
- **Infrastructure:** Docker, Docker Compose (service-name networking; Postgres & Redis are **not** exposed publicly)
- **Testing:** Pytest, pytest-asyncio, HTTPX, aiosqlite

---

## Prerequisites

- **Docker Engine** and **Docker Compose v2** (recommended for running the full stack)
- For local non-Docker development/testing:
  - Python 3.12+
  - Node.js 20+ and npm (or pnpm)
  - Optional: OpenAI API key and/or Google Gemini API key for real-provider verification

---

## Environment Configuration

Copy `.env.example` to `.env` and update secrets before starting services:

```bash
cp .env.example .env
```

Generate a strong `SECRET_KEY`:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Key variables:
- `DATABASE_URL` — Async PostgreSQL connection string (`postgresql+asyncpg://...`)
- `REDIS_URL` — Async Redis URL (`redis://redis:6379/0` inside Compose)
- `OPENAI_API_KEY`, `OPENAI_MODEL` (default `gpt-5.4-mini`)
- `GEMINI_API_KEY`, `GEMINI_MODEL` (default `gemini-3.5-flash-lite`), `GEMINI_BASE_URL`
- `TOMATO_EVAL_MODE` — Reserved evaluation flag (`false` by default)
- `SECRET_KEY` — Application secret (never commit `.env`)
- `CORS_ORIGINS` — Explicit comma-separated allowed origins
- `FRONTEND_API_URL`, `NEXT_PUBLIC_CONTROL_PLANE_URL`, `NEXT_PUBLIC_GATEWAY_URL`

> Never place provider API keys (`OPENAI_API_KEY`, `GEMINI_API_KEY`) in any `NEXT_PUBLIC_*` variable.

---

## Docker Setup

```bash
# Build and start all services (postgres, redis, one-shot migrate, gateway, control-plane, trace-worker, refund-agent, frontend)
docker compose up --build -d

# Check container health (migrate should show Exited (0); all 7 long-running services should be healthy)
docker compose ps

# Follow logs
docker compose logs -f migrate gateway control-plane trace-worker refund-agent
```

Exposed host ports:
- Frontend Admin Console: `http://localhost:3000`
- Gateway API: `http://localhost:8000`
- Control Plane API: `http://localhost:8001`
- Refund Agent API: `http://localhost:8002`
- PostgreSQL, Redis & Trace Worker: **internal Docker network only** (not published to host)

Stop services (preserving database & Redis volumes):

```bash
docker compose down
```

---

## Database Migrations (Alembic)

Migrations (`0001` → `0007`) are managed exclusively via Alembic by a **single dedicated one-shot `migrate` service** (`database/Dockerfile.migrate`) that completes successfully before `gateway`, `control-plane`, `trace-worker`, or `refund-agent` start (`depends_on: migrate: condition: service_completed_successfully`). Individual application services do not run migrations concurrently.

Verify migration state and schema on the running stack:

```bash
# Check Alembic head & current applied revision
docker compose run --rm migrate alembic -c /app/database/alembic.ini heads
docker compose run --rm migrate alembic -c /app/database/alembic.ini current

# Verify tables, pgvector extension, and HNSW index (uses POSTGRES_USER / POSTGRES_DB from .env)
docker compose exec postgres psql -U tomato -d tomato_ai -c "\dt" -c "\dx" -c "SELECT indexname FROM pg_indexes WHERE tablename = 'semantic_cache_entries';"
```

> All `/health/ready` endpoints verify both `SELECT 1` and required milestone tables exist, returning HTTP `503` (`schema_not_migrated`) if migrations have not been applied.

---

## Swagger Documentation

- Gateway Swagger UI: `http://localhost:8000/docs`
- Control Plane Swagger UI: `http://localhost:8001/docs`
- Refund Agent Swagger UI: `http://localhost:8002/docs`

Health checks:
- `GET http://localhost:8000/health` (liveness + safe provider configured flags)
- `GET http://localhost:8000/health/ready` (checks PostgreSQL `SELECT 1` + required tables and Redis `PING`)
- `GET http://localhost:8001/health` / `GET http://localhost:8001/health/ready`
- `GET http://localhost:8002/health` (liveness + `gateway_url` & `gateway_status`) / `GET http://localhost:8002/health/ready` (checks M8 tables)

---

## Quick Start API Workflows

### 1. Create a Team (returns one-time initial API key)

```bash
curl -X POST http://localhost:8001/api/teams \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Checkout Experience",
    "default_provider": "openai",
    "rpm_limit": 120,
    "budget_inr": 25000,
    "initial_key_name": "prod-primary"
  }'
```

Save `initial_api_key.api_key` immediately. Only its **SHA-256 hash** and safe `key_prefix` are stored.

### 2. Generate an Additional API Key

```bash
curl -X POST http://localhost:8001/api/teams/<TEAM_ID>/keys \
  -H "Content-Type: application/json" \
  -d '{"name": "staging"}'
```

List key metadata (never returns hashes or raw keys):

```bash
curl http://localhost:8001/api/teams/<TEAM_ID>/keys
```

Revoke a key:

```bash
curl -X POST http://localhost:8001/api/teams/<TEAM_ID>/keys/<KEY_ID>/revoke
```

### 3. Call the Gateway (non-streaming)

Uses `model: "auto"`, which resolves to the team's `default_provider`:

```bash
curl -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer <TEAM_API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "auto",
    "messages": [{"role": "user", "content": "Reply with OK."}],
    "temperature": 0.2,
    "max_tokens": 32
  }'
```

Explicit provider/model override:
- `"model": "gpt-5.4-mini"` or `"model": "openai/gpt-5.4-mini"`
- `"model": "gemini-3.5-flash-lite"` or `"model": "gemini/gemini-3.5-flash-lite"`

### 4. Test SSE Streaming

```bash
curl -N -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer <TEAM_API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "auto",
    "messages": [{"role": "user", "content": "Count from 1 to 5."}],
    "stream": true
  }'
```

Responses arrive as `text/event-stream` lines (`data: {...}`) ending with `data: [DONE]`.

### 5. Test Tool-Call Responses

```bash
curl -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer <TEAM_API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "auto",
    "messages": [{"role": "user", "content": "Check status for order ORD-42"}],
    "tools": [{
      "type": "function",
      "function": {
        "name": "get_order_status",
        "description": "Look up an order status by ID.",
        "parameters": {
          "type": "object",
          "properties": {"order_id": {"type": "string"}},
          "required": ["order_id"]
        }
      }
    }],
    "tool_choice": "auto"
  }'
```

---

## Verifying Real Providers

Automated unit/integration tests use deterministic stubs and do **not** call live APIs. To verify real OpenAI and Gemini credentials:

1. Set `OPENAI_API_KEY` and/or `GEMINI_API_KEY` in `.env`.
2. Restart `gateway`: `docker compose restart gateway`.
3. Check `GET http://localhost:8000/health` and confirm `providers.openai.configured` / `providers.gemini.configured` are `true`.
4. Send non-streaming, streaming (`"stream": true`), and tool-call requests using explicit `"model": "openai/<OPENAI_MODEL>"` and `"model": "gemini/<GEMINI_MODEL>"`.

### Known Provider Compatibility Notes

- **Google Gemini (OpenAI-compatible endpoint):**
  - Streaming chunks may omit `usage` fields depending on model version.
  - Streamed `tool_calls` deltas can occasionally omit `index`; `GeminiProvider` normalizes missing `index` values to preserve OpenAI-compatible chunk structures.
  - Only standard OpenAI chat completion parameters (`model`, `messages`, `temperature`, `max_tokens`, `tools`, `tool_choice`, `top_p`, `stop`, `stream`) are forwarded.

---

## Running Automated Tests Locally

```bash
# Gateway unit tests
cd services/gateway
pytest

# Control Plane unit tests
cd services/control-plane
pytest

# End-to-end M1 integration test (runs Alembic upgrade + both apps)
pytest tests/integration/test_m1_end_to_end.py
```

---

## Troubleshooting

- **401 Unauthorized on `/v1/chat/completions`:** Verify `Authorization: Bearer tmt_...` header format and confirm the key is still active (`is_active: true`) and its team status is `active`.
- **503 Provider not configured:** Set `OPENAI_API_KEY` or `GEMINI_API_KEY` in `.env` and restart the gateway container.
- **503 on `/health/ready`:** Check `checks.database` and `checks.redis` in the JSON payload and inspect `docker compose logs postgres redis`.
- **Frontend cannot reach APIs:** Confirm `NEXT_PUBLIC_CONTROL_PLANE_URL` and `NEXT_PUBLIC_GATEWAY_URL` match the host ports and that `CORS_ORIGINS` includes `http://localhost:3000`.
- **Docker Compose fails with missing `.env`:** Copy `.env.example` to `.env` before running `docker compose up --build -d`, and ensure `POSTGRES_PASSWORD` matches the password embedded in `DATABASE_URL`.

---

## Security Verification Summary

- `next` upgraded from `15.2.4` to **`15.5.31`** (resolves critical CVSS 10.0 `GHSA-9qr9-h5gf-34mp` / CVE-2025-66478).
- `npm audit` after upgrade reports **0 critical** vulnerabilities and 2 remaining advisories (1 high, 1 moderate) in Next.js's transitive `postcss <=8.5.22` dependency (automated fix requires a breaking jump to `next@16.5.3`, intentionally not applied).
- Static scan of `frontend/.next/static/` and source directories confirmed no real API keys, tokens, or secrets are exposed in client bundles.

---

## Milestone 2 — Routing & Resilience

### Routing Policies
Configure per team via `PUT http://localhost:8001/api/teams/<TEAM_ID>/policy`:
- `default` — team's `default_provider` first, with cross-provider fallback
- `best_quality` — orders providers/models using configurable `ROUTING_QUALITY_SCORES`
- `cost_optimized` — prefers Gemini Flash ahead of OpenAI mini
- `latency_optimized` — orders providers by Redis-tracked EMA latency
- `reliability_first` — prefers `closed` circuits over `half_open` and `open`
- `openai_only` / `gemini_only` — pinned single-provider routing (no failover)

### Response Headers (added alongside M1 headers)
- `X-Tomato-Routing-Policy` — active policy applied
- `X-Tomato-Attempts` — total upstream attempts made
- `X-Tomato-Fallback-Used` — `true` if a secondary provider served the request

### Circuit Breaker Status & Live Redis Test
Inspect non-secret circuit breaker snapshots at `GET http://localhost:8000/health/routing`.

When a live Redis server is running, execute the real Redis circuit breaker integration test:

```bash
TEST_REDIS_URL="redis://localhost:6379/0" pytest services/gateway/tests/test_circuit_breaker.py -k test_real_redis
```

Streaming failover happens **only before the first SSE chunk is sent**; mid-stream errors emit a sanitized SSE error event and `[DONE]` without splicing another provider.

Optional M2 environment variables (see `.env.example`): `ROUTING_FALLBACK_ENABLED`, `ROUTING_MAX_RETRIES`, `ROUTING_RETRY_BASE_DELAY_SECONDS`, `ROUTING_RETRY_MAX_DELAY_SECONDS`, `CIRCUIT_BREAKER_ENABLED`, `CIRCUIT_BREAKER_FAILURE_THRESHOLD`, `CIRCUIT_BREAKER_RECOVERY_TIMEOUT_SECONDS`, `CIRCUIT_BREAKER_HALF_OPEN_SUCCESS_THRESHOLD`, `CIRCUIT_BREAKER_KEY_PREFIX`, `ROUTING_QUALITY_SCORES`, `CHAOS_HOOK_ENABLED` (auto-ignored when `ENVIRONMENT=production`).

Chaos testing header (requires valid Bearer auth; does not alter circuit breaker state):

```bash
curl -X POST http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer <TEAM_API_KEY>" \
  -H "X-Tomato-Chaos: fail-provider=openai" \
  -H "Content-Type: application/json" \
  -d '{"model":"auto","messages":[{"role":"user","content":"test failover"}]}'
```

---

## Milestone 3 — Budgets, Pricing & Rate Limiting

### Per-Team Budgets & Usage APIs
- `GET /api/teams/budgets/summary` — summary across all teams
- `GET /api/teams/{team_id}/budget` — configured limits, consumption, active reservations, remaining balance, and `usage_source` breakdown
- `PUT /api/teams/{team_id}/budget` — set `monthly_token_budget`, `budget_inr` (monthly INR cap; `0` = no cap), and optional `daily_spend_limit_inr`
- `GET /api/teams/{team_id}/usage` — paginated, strictly team-isolated `usage_records`
- `PUT /api/teams/{team_id}/keys/{key_id}/limit` — set or clear per-API-key `rpm_limit` override (falls back to `team_policies.rpm_limit` when `null`)

### Budget Reservation Lifecycle
1. Estimate prompt tokens (`ceil(chars/4)`) + output reserve (`max_tokens` or `DEFAULT_COMPLETION_TOKEN_RESERVE`).
2. Atomically lock team row (`SELECT ... FOR UPDATE` on PostgreSQL; per-team `asyncio.Lock` on SQLite tests), expire stale active reservations past `expires_at`, verify `consumed + active_reserved + requested <= limit`, and insert `budget_reservations(status='active')`.
3. Reject exceeding requests with OpenAI-compatible HTTP `429` (`budget_exceeded`, `token_budget_exceeded`, or `daily_budget_exceeded`).
4. Execute provider call (retries & failover do **not** double-count).
5. On success: idempotently reconcile against actual provider usage (`usage_source='provider'`). For OpenAI SSE streams, `stream_options.include_usage` is requested; if a stream omits usage, fallback usage is explicitly tagged `usage_source='estimated'` — never disguised as provider usage.
6. On failure/timeout/abort: release reservation immediately (`status='released'`). Stale reservations from crashed workers auto-transition to `expired`.

### Centralized INR Pricing Configuration
Tomato AI ships with verified Decimal reference pricing for its default non-deprecated models (USD→INR `92.80`) and lets operators override rates via `MODEL_PRICING_JSON` in `.env`:

```json
{
  "openai/gpt-5.4-mini": {
    "input_per_1m_inr": "69.60",
    "output_per_1m_inr": "417.60",
    "source": "openai_api_usd_0.75_4.50_fx_92.80_2026-12",
    "verified": true
  },
  "gemini/gemini-3.5-flash-lite": {
    "input_per_1m_inr": "27.84",
    "output_per_1m_inr": "232.00",
    "source": "google_gemini_api_usd_0.30_2.50_fx_92.80_2026-12",
    "verified": true
  }
}
```

- When a model has no entry, cost is recorded as `0.000000` with `pricing_status='unconfigured'`.
- When `verified` is `false`, `pricing_status='requires_confirmation'`.
- Update process: verify current USD/token pricing from OpenAI/Google pricing docs, convert at your finance-approved FX rate to INR per 1M tokens, update `MODEL_PRICING_JSON`, and restart `gateway`.

### Distributed Per-API-Key Rate Limiting
- Redis Sorted Set sliding-window log (`tomato:rl:{api_key_id}`), executed atomically via Lua script.
- Runs **after** authentication so revoked/invalid keys never consume quota.
- Returns HTTP `429` (`code: "rate_limit_exceeded"`) with `Retry-After`, `X-RateLimit-Limit`, and `X-RateLimit-Remaining`.
- Fails open with a warning log on transient Redis outages by default (`RATE_LIMIT_FAIL_MODE=open`). Set `RATE_LIMIT_FAIL_MODE=closed` to return HTTP `503 rate_limiter_unavailable` (never `429 rate_limit_exceeded`) when Redis is unreachable.
- When an INR budget (monthly or daily) is enabled and any eligible candidate model lacks configured pricing, the gateway rejects the request with HTTP `503 pricing_unavailable` instead of allowing zero-cost bypass. Teams with no INR cap enabled may still proceed with `pricing_status='unconfigured'`.
- Live Redis integration test:

```bash
TEST_REDIS_URL="redis://localhost:6379/0" pytest services/gateway/tests/test_m3_rate_limit.py -k test_real_redis
```

---

## Milestone 4 — Semantic Caching (PostgreSQL + pgvector)

### Architecture & Pipeline Order
`Authentication → Rate Limiting → (Guardrails M5 hook) → Semantic Cache Lookup → Budget Reservation → Provider Routing → Response → Cache Storage`

- Storage uses **PostgreSQL + `pgvector`** (`semantic_cache_entries` with native `vector(EMBEDDING_DIMENSIONS)` column and `hnsw` cosine index) — no Qdrant or additional vector database required.
- Every lookup filters strictly by `team_id`, `embedding_model`, `embedding_dim`, `request_fingerprint`, and `expires_at > NOW()`. Changing embedding models or dimensions never produces cross-model false matches.
- **Cache hits** bypass budget reservation, provider execution, retries, circuit breakers, and `usage_records`.
- **Raw prompts and sensitive PII** are never stored in `semantic_cache_entries`.
- **Eligibility exclusions:** tool/function calls, unredacted PII (email, phone, Aadhaar/PAN, card-like numbers, SSN, API keys/tokens), `X-Tomato-No-Cache: true` / `Cache-Control: no-store`, multi-turn assistant histories, `n > 1`, `temperature > CACHE_MAX_TEMPERATURE`, failed responses, and incomplete streams.
- **Streaming:** Only completed, non-tool streams are cached; cache hits replay as OpenAI-compatible SSE chunks ending with `data: [DONE]`.

### Cache Configuration & Invalidation APIs (Control Plane)
- `GET /api/teams/cache/summary` — cache config, hit rate, latencies, and **estimated** savings per team
- `GET/PUT /api/teams/{team_id}/cache/config` — toggle `cache_enabled`, `cache_similarity_threshold` (0.5–1.0), and `cache_ttl_seconds`
- `GET /api/teams/{team_id}/cache/entries` — safe metadata only (no prompts or vectors)
- `DELETE /api/teams/{team_id}/cache` — invalidate all entries for a team
- `DELETE /api/teams/{team_id}/cache/{entry_id}` — invalidate a single entry
- `POST /api/cache/cleanup` — delete expired entries

### Estimated Savings vs Confirmed Billing
`cache_metrics.estimated_savings_inr` records the estimated cost of avoided provider calls based on the cached entry's `cache_metadata.estimated_cost_inr` (from configured `MODEL_PRICING_JSON`). It is stored separately from `usage_records` and explicitly labeled as an **estimate** in the `/cache` dashboard.

### Live pgvector Integration Test
```bash
TEST_DATABASE_URL="postgresql+asyncpg://tomato:<pw>@localhost:5432/tomato_ai" \
  pytest tests/integration/test_m4_pgvector_cache.py -v
```

---

## Milestone 5 — Guardrails

### Pipeline Order
`Authentication → Rate Limiting → Input Guardrails → Semantic Cache Lookup → Budget Reservation → Provider Routing → Output Guardrails → Response → Cache Storage`

- **PII & Secret Redaction:** Detects email, Indian mobile (`+91`/`0`/`[6-9]\d{9}`), Aadhaar, PAN, Luhn-checked cards, SSN, and API keys/tokens before provider calls and logs. Requests with PII never enter embeddings or semantic cache. Optional placeholder restoration (`pii_restore_placeholders`) restores **only** non-secret contact placeholders (`EMAIL`, `PHONE_IN`) — never secrets or government IDs.
- **Blocked Topics:** Extensible `TopicDetector` protocol (`LayeredTopicDetector` combines word-boundary phrase matching and semantic synonym clusters). Blocked requests return HTTP `400 blocked_topic` **before** embeddings, cache, budgets, or providers.
- **Prompt-Injection Protection:** Weighted rules covering instruction override, jailbreak personas, secret/prompt exfiltration, cross-tenant data access, boundary spoofing, and embedded `<context>`/`<document>` untrusted blocks. Configurable per team (`block` → HTTP `400`, or `flag`).
- **JSON Schema Validation & Single Repair Retry:** Supports OpenAI `response_format: {"type": "json_schema", ...}` and `X-Tomato-Json-Schema`. Invalid outputs trigger **at most one** controlled repair retry accounted separately as `{request_id}_repair`. Failures return HTTP `422 json_schema_validation_failed` and are never cached.
- **Control Plane APIs:** `GET /api/teams/guardrails/summary`, `GET/PUT /api/teams/{team_id}/guardrails`.

### Security Limitations
Heuristic PII, blocked-topic, and prompt-injection detectors cannot prevent every adversarial paraphrase or obfuscation. Treat them as defense-in-depth alongside API-key auth, team isolation, least-privilege tooling, and output validation.

---

## Milestone 6 — Prompt Registry & Evaluation System

### Gateway Prompt Reference Contract
Callers may reference a team-owned prompt on `POST /v1/chat/completions` using either the JSON body `prompt` object or headers:

```json
{
  "model": "gpt-5.4-mini",
  "messages": [{ "role": "user", "content": "Where is my refund?" }],
  "prompt": {
    "name": "refund-assistant",
    "version": 2,
    "variables": { "brand": "Tomato" }
  }
}
```

- Headers alternative: `X-Tomato-Prompt-Name: refund-assistant` and optional `X-Tomato-Prompt-Version: 2`.
- Omitting `version` resolves the team's currently promoted production version (`409 no_promoted_version` if none is promoted).
- Required `{{variable}}` placeholders are validated before execution (`400 missing_prompt_variables`) and substituted in a single safe pass (no `str.format` or `eval`).
- User-supplied `variables` are evaluated by M5 input guardrails independently of `system`-role template text; blocked topics, injections, and PII are handled before cache lookup and provider calls.
- Cache fingerprints include `<prompt_id>:v<version_number>` so responses from different prompts or versions never collide.
- Requests without a prompt reference continue through the exact existing OpenAI-compatible path.

### Control Plane Prompt Registry APIs
- `POST /api/teams/{team_id}/prompts` — create prompt and immutable `v1` draft
- `GET /api/teams/{team_id}/prompts?search=&tag=` — list prompts
- `GET /api/teams/{team_id}/prompts/{prompt_id}` — retrieve prompt with version history
- `POST /api/teams/{team_id}/prompts/{prompt_id}/versions` — create immutable new version (`v+1`)
- `GET /api/teams/{team_id}/prompts/{prompt_id}/versions` — list versions
- `GET /api/teams/{team_id}/prompts/{prompt_id}/versions/{version_number}` — retrieve specific version
- `POST /api/teams/{team_id}/prompts/{prompt_id}/versions/{version_number}/promote` — promote or roll back immediately without restarting services (records `promoted_at` and actor from `X-Tomato-Actor` or request body `promoted_by`)

### Dataset & Evaluation APIs
- **Datasets:** `POST/GET /api/teams/{team_id}/datasets`, `GET/PUT/DELETE /api/teams/{team_id}/datasets/{dataset_id}` (edits bump `version`; deletion preserves completed `eval_runs.dataset_snapshot`).
- **Evaluations:**
  - `POST /api/teams/{team_id}/evaluations` (`202 Accepted`; requires `X-Tomato-Eval-Api-Key` or `EVAL_GATEWAY_API_KEY`, ≥ 2 distinct models, optional `idempotency_key`)
  - `GET /api/teams/{team_id}/evaluations` — list runs
  - `GET /api/teams/{team_id}/evaluations/{run_id}` — run status and per-combination aggregates
  - `GET /api/teams/{team_id}/evaluations/{run_id}/cases` — per-case scores, sanitized previews, latencies, tokens, and errors
  - `POST /api/teams/{team_id}/evaluations/{run_id}/cancel` — cooperative cancellation
  - `GET /api/teams/{team_id}/evaluations/{run_id}/compare` — comparison table with trade-off summary (never auto-promotes)

### Evaluation Execution Flow, Scoring & Cost Accounting
- Runs execute asynchronously in the background (`asyncio.create_task` inside Control Plane; standalone worker directory reserved in `services/workers/eval_runner`).
- Every case calls the real Gateway `POST /v1/chat/completions` with `X-Tomato-No-Cache: true` so M1 auth, M2 routing, M3 budgets/rate limits, and M5 guardrails are never bypassed.
- Scoring methods are always labeled explicitly:
  - `deterministic`: exact/substring match and `expected_properties` (`contains`, `not_contains`, `min_chars`, `max_chars`, `regex`, `json_required_keys`).
  - `rubric_heuristic`: keyword-overlap fallback when only free-text `rubric` is provided (explicitly **not** an LLM judge).
- Cost & token accounting pull directly from `usage_records`: `usage_source` distinguishes `provider`, `estimated`, and `unavailable`; unconfigured model pricing reports `estimated_cost_inr: null` (`pricing_status: "unconfigured"`), never a fabricated `0`.

### M6 Environment Variables (Optional)
- `GATEWAY_URL=http://gateway:8000`
- `EVAL_REQUEST_TIMEOUT_SECONDS=60`
- `EVAL_GATEWAY_API_KEY=` (leave empty to require per-request `X-Tomato-Eval-Api-Key`)

---

## Milestone 7 — Observability, Distributed Tracing & Analytics

### Asynchronous Trace Pipeline
`Gateway → Redis Stream (tomato:traces) → Trace Worker (consumer group) → PostgreSQL (request_traces) → Control Plane Observability API → Dashboard`

- Gateway enqueues **sanitized metadata** to Redis Streams without performing synchronous PostgreSQL trace writes.
- Redis outage policy is controlled by `TRACE_REDIS_MODE`: `best_effort` (default — preserves gateway availability and records `dropped_count` on `GET /health/observability`) or `strict` (returns HTTP `503 trace_pipeline_unavailable`).
- Standalone `trace-worker` (`services/workers/trace_worker/`) provides consumer groups, idempotent persistence (unique `request_id`), `XAUTOCLAIM` recovery on restart, bounded retries (`TRACE_MAX_RETRIES`), dead-letter stream (`tomato:traces:dlq`), periodic retention cleanup (`TRACE_RETENTION_DAYS`), heartbeat metrics (`tomato:traces:worker_stats`), and graceful shutdown.

### Privacy & Security Rules
- Raw API keys, credentials, passwords, user prompts, provider responses, prompt variables, evaluation dataset contents, and PII values are **never** stored in traces.
- `pii_categories` stores category names only (e.g. `["EMAIL", "PHONE_IN"]`); `provider_failure_reason` passes through `redact_sensitive_text`.
- Unconfigured pricing is persisted as `NULL` (`pricing_status: "unconfigured"`), never fabricated `0`; estimated cache savings are tracked separately from provider spend.

### Observability & Trace APIs (Control Plane)
- `GET /api/teams/{team_id}/observability/summary`
- `GET /api/teams/{team_id}/observability/traffic`
- `GET /api/teams/{team_id}/observability/latency`
- `GET /api/teams/{team_id}/observability/cost`
- `GET /api/teams/{team_id}/observability/providers`
- `GET /api/teams/{team_id}/traces` (filters: `start`, `end`, `provider`, `model`, `status`, `request_id`, `eval_run_id`, `limit`, `offset`)
- `GET /api/teams/{team_id}/traces/{request_id}` (strictly team-isolated)
- `GET /api/observability/health`
- `GET /api/observability/queue`
- `POST /api/observability/retention/cleanup?retention_days=30`
- Gateway: `GET /health/observability`

### M7 Environment Variables (Optional)
- `TRACE_ENABLED=true`, `TRACE_STREAM_KEY=tomato:traces`, `TRACE_STREAM_MAXLEN=50000`
- `TRACE_DLQ_KEY=tomato:traces:dlq`, `TRACE_CONSUMER_GROUP=tomato-trace-workers`
- `TRACE_REDIS_MODE=best_effort`, `TRACE_BATCH_SIZE=50`, `TRACE_MAX_RETRIES=3`
- `TRACE_CLAIM_IDLE_MS=30000`, `TRACE_RETENTION_DAYS=30`

---

## Milestone 8 — Refund Resolution Reference Agent

Standalone service under `services/refund-agent/` demonstrating a production-style product team consuming **Tomato AI Gateway** exclusively (`POST /v1/chat/completions`, zero direct OpenAI/Gemini SDK imports, zero provider API keys).

### Demo Workflow
1. Create a dedicated `refund-agent` team + API key via `/teams`, and register/promote `refund-resolution-agent` (template in `services/refund-agent/app/prompt_template.py`) via `/prompts`.
2. Set `REFUND_AGENT_API_KEY` in `.env` and start `docker compose up -d --build` (includes `refund-agent` on `:8002`).
3. Open `http://localhost:3000/refund-agent`, choose a fictional sample customer (`CUST-101`–`CUST-105`), inspect orders (`ORD-1001`–`ORD-1009`), and chat with the assistant.
4. Confirm eligible refunds through the explicit **Confirmation** card (`POST /api/orders/{order_id}/refunds` with `confirmed: true`).
5. Trigger **Simulate Processed** or **Simulate Failed** (clearly labeled simulated — **no real payments occur**).
6. Open `/observability` filtered by the `refund-agent` team to inspect M7 traces, prompt version, tool turns, tokens, latency, and cost status.

### Key Endpoints (`:8002`)
- `GET /health`, `GET /api/diagnostics`, `GET /api/customers`
- `GET /api/customers/{customer_id}/orders`
- `GET /api/orders/{order_id}?customer_id=...`
- `POST /api/orders/{order_id}/check-eligibility`
- `POST /api/orders/{order_id}/refunds` (`confirmed: true` required)
- `GET /api/refunds/{refund_id}?customer_id=...`
- `POST /api/refunds/{refund_id}/simulate-processing`
- `POST /api/chat` (Gateway-only multi-step tool-calling loop)

### M8 Environment Variables
- `REFUND_AGENT_PORT=8002`, `REFUND_AGENT_API_KEY=` (team key only), `REFUND_AGENT_MODEL=auto`
- `REFUND_AGENT_PROMPT_NAME=refund-resolution-agent`, `REFUND_AGENT_USE_PROMPT_REGISTRY=true`
- `REFUND_AGENT_SERVICE_TOKEN=`, `REFUND_AGENT_SEED_ON_STARTUP=true`, `REFUND_WINDOW_DAYS=30`
- Frontend server-only proxy vars: `REFUND_AGENT_URL` (e.g. `http://refund-agent:8002` in Compose), `REFUND_AGENT_SERVICE_TOKEN`, `DEMO_ACCESS_CODE`, `DEMO_SESSION_SECRET` (never prefixed with `NEXT_PUBLIC_`).

---

## Deploying to Render

Use the root-level [`render.yaml`](./render.yaml) Blueprint for a zero-cost initial deployment (`plan: free` on all active resources; `tomato-trace-worker` disabled by default). See **[docs/RENDER_DEPLOYMENT.md](./docs/RENDER_DEPLOYMENT.md)** for full instructions, one-time Alembic migrations, public URL wiring, demo passcode setup, and troubleshooting.
