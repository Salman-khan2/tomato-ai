# Tomato AI Platform — Architecture Specification

Tomato AI Platform is a modular, OpenAI-compatible internal LLM gateway and control plane engineered for **40 product teams**. It centralizes authentication, distributed routing and failover, token/INR budget accounting, semantic caching, guardrails, prompt versioning, evaluations, asynchronous observability, and a reference tool-calling agent across a single cohesive monorepo.

> **Source of Truth:** Every service, directory path, API route, table, environment variable, and diagram in this document reflects the actual repository configuration and source code as of December 2026. No credentials or secret values are included.

---

## 1. Project Overview & Architectural Goals

### Problem Statement
Product teams integrating LLMs directly face duplicated provider credentials, uncontrolled spend, inconsistent retry/failover logic, PII leakage into prompts/logs, unversioned prompt changes, and zero cross-team observability.

### Architectural Goals
- **Single OpenAI-Compatible Entry Point:** Callers target `POST /v1/chat/completions` on the Gateway with Bearer team API keys (`tmt_...`), supporting non-streaming JSON, Server-Sent Events (SSE), and tool/function calling.
- **Strict Tenant Isolation:** Teams are isolated across API keys, policies, budgets, usage records, semantic cache vectors, guardrail events, prompts, evaluation datasets, and request traces.
- **Financial & Operational Safety:** Fail-closed INR budget reservation when pricing is unconfigured; atomic reservation/reconciliation preventing concurrent overspend; Redis-backed sliding-window RPM rate limits; and layered PII/topic/injection guardrails.
- **Zero-Trust Reference Agent Design:** The Refund Resolution Agent (`services/refund-agent`) holds **zero** LLM provider SDKs or API keys and communicates with LLMs exclusively through the Gateway.
- **Non-Blocking Observability:** Trace persistence runs asynchronously via Redis Streams and a standalone consumer-group worker so database latency never blocks LLM inference or streaming.
- **Cost-Aware Deployability:** Runs locally as a full Docker Compose stack (7 long-running services + 1 one-shot Alembic migration container) and deploys cleanly to Render on a zero-cost initial blueprint (`render.yaml`).

### Implementation Maturity Matrix

| Capability / Component | Status | Evidence in Codebase |
| --- | --- | --- |
| Gateway (`POST /v1/chat/completions`, SSE, tools, `model="auto"`) | **Implemented** | `services/gateway/app/api/chat.py` |
| OpenAI & Gemini adapters (OpenAI-compatible API) | **Implemented** *(mock-tested; live API keys user-supplied)* | `services/gateway/app/providers/` |
| Routing policies, retries, failover, Redis circuit breaker & chaos hook | **Implemented** | `services/gateway/app/routing/` |
| Budgets, atomic reservations, pricing registry & per-key RPM limiter | **Implemented** | `services/gateway/app/accounting/`, `middleware/rate_limit.py` |
| Semantic caching (PostgreSQL + `pgvector` HNSW cosine index) | **Implemented** | `services/gateway/app/cache/`, `0003_m4_semantic_cache.py` |
| Guardrails (PII redaction, blocked topics, injection, JSON schema repair) | **Implemented** | `services/gateway/app/guardrails/` |
| Prompt Registry & Evaluation Runner | **Implemented** *(runs inside Control Plane)* | `services/control-plane/app/prompts/`, `evaluations/` |
| Standalone Eval Runner Worker | **Planned / Reserved** | `services/workers/eval_runner/README.md` |
| Observability traces (Redis Streams producer + worker + analytics API) | **Implemented** *(worker disabled in free `render.yaml`)* | `services/workers/trace_worker/`, `observability/` |
| Refund Resolution Agent + Next.js server-side auth proxy | **Implemented** | `services/refund-agent/`, `frontend/src/app/api/` |
| Admin Dashboard pages (`/`, `/teams`, `/providers`, `/budgets`, `/cache`, `/guardrails`, `/prompts`, `/evaluations`, `/observability`, `/logs`, `/refund-agent`) | **Implemented** | `frontend/src/app/` |
| Platform Settings page (`/settings`) | **Planned / Placeholder** | `frontend/src/app/settings/page.tsx` (`MilestonePlaceholder`) |
| Control Plane Admin Authentication / RBAC | **Planned / Not Implemented** | Control Plane APIs currently have no user auth |
| LLM-as-a-Judge Evaluation Scoring | **Planned / Not Implemented** | Only `deterministic` and `rubric_heuristic` scorers exist |

---

## 2. High-Level System Architecture

```mermaid
flowchart TB
    subgraph Clients["Clients & Product Teams"]
        Browser["Browser / Admin User"]
        TeamApp["Product Team Service<br/>(Bearer tmt_...)"]
    end

    subgraph FrontendLayer["Frontend Service (:3000)"]
        NextUI["Next.js 15 App Router UI<br/>(Dashboard & /refund-agent)"]
        DemoAuth["Demo Auth API<br/>(/api/demo-auth/*)"]
        RAProxy["Refund Agent Proxy<br/>(/api/refund-agent/[...path])"]
    end

    subgraph CoreServices["Backend Services"]
        GW["Gateway Service (:8000)<br/>FastAPI OpenAI-Compatible API"]
        CP["Control Plane (:8001)<br/>FastAPI Admin & Eval Runner"]
        RA["Refund Agent (:8002)<br/>FastAPI Tool-Calling Reference App"]
        TW["Trace Worker<br/>(Redis Streams Consumer)"]
    end

    subgraph DataLayer["Private Data Layer (No Public Ports)"]
        PG[("PostgreSQL 16 + pgvector<br/>(0001–0007 Alembic Schema)")]
        RD[("Redis 7 / Render Key Value<br/>(Rate Limit, CB, Streams)")]
    end

    subgraph Providers["Upstream LLM Providers"]
        OAI["OpenAI API<br/>(gpt-5.4-mini / Embeddings)"]
        GEM["Google Gemini<br/>(OpenAI-Compatible API)"]
    end

    Browser --> NextUI
    NextUI -->|"Same-origin cookie"| DemoAuth
    NextUI -->|"Same-origin + HttpOnly cookie"| RAProxy
    RAProxy -->|"X-Service-Token"| RA
    NextUI -->|"Direct HTTPS/HTTP"| CP
    NextUI -->|"Health / status"| GW

    TeamApp -->|"Authorization: Bearer"| GW
    RA -->|"Gateway-only /v1/chat/completions"| GW
    CP -->|"Evals via Gateway (X-Tomato-No-Cache)"| GW

    GW --> OAI
    GW --> GEM
    GW --> PG
    GW -->|"Lua RL / CB / XADD"| RD

    CP --> PG
    CP --> RD

    RA --> PG

    RD -->|"XREADGROUP / XAUTOCLAIM"| TW
    TW -->|"Idempotent insert"| PG
```

### Monorepo Structure

```text
TomatoAI/
├── services/
│   ├── gateway/                 # FastAPI LLM gateway (:8000)
│   │   ├── app/
│   │   │   ├── api/             # chat.py, health.py, eval_hooks.py
│   │   │   ├── core/            # config, database, redis_client, models, schemas, security, logging
│   │   │   ├── providers/       # base.py, openai_provider.py, gemini_provider.py, registry.py
│   │   │   ├── middleware/      # auth.py (Bearer SHA-256), rate_limit.py (Redis Lua)
│   │   │   ├── routing/         # selector.py, policies.py, circuit_breaker.py, resilience.py
│   │   │   ├── cache/           # embeddings.py, eligibility.py, store.py, sse_replay.py
│   │   │   ├── guardrails/      # engine.py, pii.py, topics.py, injection.py, schema_validator.py
│   │   │   ├── accounting/      # pricing.py, tokens.py, budgets.py
│   │   │   ├── prompts/         # resolver.py (safe {{var}} substitution)
│   │   │   └── observability/   # tracer.py (non-blocking Redis Streams producer)
│   │   ├── tests/
│   │   ├── requirements.txt
│   │   └── Dockerfile
│   ├── control-plane/           # FastAPI admin & analytics API (:8001)
│   │   ├── app/
│   │   │   ├── core/            # config, database, redis_client, models, security
│   │   │   ├── teams/           # CRUD + initial API key provisioning
│   │   │   ├── api_keys/        # Create, list metadata, revoke, per-key RPM override
│   │   │   ├── policies/        # Per-team routing_policy & default_provider
│   │   │   ├── budgets/         # Monthly/daily INR & token budgets, usage queries
│   │   │   ├── cache/           # Semantic cache config, metadata, invalidation, cleanup
│   │   │   ├── guardrails/      # PII, blocked-topic, injection, schema settings
│   │   │   ├── prompts/         # Versioned immutable prompts, promote & rollback
│   │   │   ├── evaluations/     # Datasets, background runner, deterministic/rubric scorer
│   │   │   └── observability/   # Summary, traffic, latency, cost, providers, traces, queue
│   │   ├── tests/
│   │   ├── requirements.txt
│   │   └── Dockerfile
│   ├── workers/
│   │   ├── trace_worker/        # Standalone Redis Streams -> PostgreSQL worker (implemented)
│   │   └── eval_runner/         # Reserved placeholder (evals currently run in Control Plane)
│   └── refund-agent/            # Gateway-only M8 reference agent (:8002, zero provider SDKs)
│       ├── app/                 # main, agent, policy, service, models, seed, prompt_template
│       ├── tools/registry.py    # Explicit allowlist of 5 Pydantic-validated tools
│       ├── tests/
│       └── Dockerfile
├── frontend/                    # Next.js 15.5.31 + TypeScript + Tailwind CSS (:3000)
│   ├── src/app/                 # App Router pages + /api/demo-auth/* + /api/refund-agent/[...path]
│   ├── src/components/          # Dashboard shell, sidebar, header, shadcn-style UI primitives
│   ├── src/lib/                 # api.ts, demo-auth.ts, refund-agent-proxy.ts, utils.ts
│   ├── tests/                   # Node 24 native unit & security tests for proxy/auth
│   └── Dockerfile               # Multi-stage standalone Next.js build
├── database/
│   ├── alembic.ini              # script_location = %(here)s/migrations
│   ├── Dockerfile.migrate       # One-shot Alembic upgrade image (Docker Compose)
│   ├── requirements.migrate.txt # alembic==1.14.0, SQLAlchemy[asyncio]==2.0.36, asyncpg==0.30.0
│   ├── init/01_enable_pgvector.sql
│   ├── migrations/              # env.py + 0001..0007 linear Alembic revision chain
│   └── seed/README.md
├── tests/integration/           # End-to-end M1–M8 & PG/pgvector integration tests
├── docs/RENDER_DEPLOYMENT.md    # Step-by-step Render Blueprint runbook
├── docker-compose.yml           # Local 7-service + one-shot migrate orchestration
└── render.yaml                  # Zero-cost Render Blueprint (6 free active resources)
```

---

## 3. Frontend Architecture

- **Framework & Stack:** Next.js `15.5.31` (patched 15.x, `output: "standalone"`), React 19, TypeScript (strict, `noEmit`, `allowImportingTsExtensions` for Node 24 native test runner), Tailwind CSS `3.4`, Lucide React, and Recharts `2.15.4`.
- **Docker Build:** Multi-stage build (`frontend/Dockerfile`) embedding `NEXT_PUBLIC_CONTROL_PLANE_URL` and `NEXT_PUBLIC_GATEWAY_URL` at **build time** via `ARG`/`ENV`. Server-only secrets (`REFUND_AGENT_URL`, `REFUND_AGENT_SERVICE_TOKEN`, `DEMO_ACCESS_CODE`, `DEMO_SESSION_SECRET`) are **never** declared as Docker build args or `NEXT_PUBLIC_*` variables.
- **App Router Pages (`frontend/src/app/`):**
  - `/` — Overview dashboard (real team/provider status, honest empty states)
  - `/teams` — Team creation, policy selection, API key provisioning & revocation
  - `/providers` — Provider configuration flags and live circuit breaker states (`GET /health/routing`)
  - `/budgets` — Monthly token/INR budgets, daily caps, consumption, and per-key RPM overrides
  - `/cache` — Semantic cache configuration, hit rates, latencies, estimated savings, and invalidation
  - `/guardrails` — PII redaction, blocked topics, prompt-injection, and JSON schema settings
  - `/prompts` — Versioned prompt editor, variable validation, immutable history, promote/rollback
  - `/evaluations` — Dataset manager, run launcher (ephemeral in-memory API key), Recharts comparison charts, per-case results
  - `/observability` (and `/logs` alias) — Summary cards, time-series charts, provider health, queue status, searchable Trace Explorer
  - `/refund-agent` — Passcode-unlocked demo UI with fictional customers, order search, Gateway chat, deterministic eligibility panel, confirmation gate, and simulated refund controls
  - `/settings` — **Placeholder** (`MilestonePlaceholder`)
- **Server-Side API Routes (`frontend/src/app/api/`):**
  - `POST /api/demo-auth/login`, `POST /api/demo-auth/logout`, `GET /api/demo-auth/session` — Demo access session lifecycle
  - `GET|POST|PUT|PATCH|DELETE /api/refund-agent/[...path]` — Dynamic allowlisted server-side proxy to `services/refund-agent`

---

## 4. Gateway Architecture

Built with FastAPI (`services/gateway/app/main.py`) and Pydantic v2 (`services/gateway/app/core/schemas.py`).

### Endpoints

| Method & Path | Purpose | Auth |
| --- | --- | --- |
| `POST /v1/chat/completions` | OpenAI-compatible chat completions (JSON, SSE, tools, prompt ref, JSON schema) | `Authorization: Bearer tmt_...` |
| `GET /health` | Liveness + safe provider configured flags & active `default_model` | None |
| `GET /health/ready` | Checks PostgreSQL (`SELECT 1` + required tables) and Redis `PING` (`503` if degraded/unmigrated) | None |
| `GET /health/routing` | Non-secret routing policies & Redis circuit breaker snapshots | None |
| `GET /health/observability` | Trace producer stats (`enqueued`, `dropped`) & stream length | None |
| `POST /api/eval/team` | Flag-gated eval team & key creation (`TOMATO_EVAL_MODE=true`; else `404`) | Flag-gated |
| `GET /api/eval/providers` | Flag-gated provider list matching `X-Tomato-Chaos` (`404` when disabled) | Flag-gated |

### Request Execution Pipeline

```mermaid
flowchart LR
    A["1. Auth<br/>(Bearer SHA-256)"] --> B["2. Rate Limit<br/>(Redis Lua RPM)"]
    B --> C["3. Prompt Resolve<br/>(Optional M6)"]
    C --> D["4. Input Guardrails<br/>(PII / Topics / Injection)"]
    D --> E["5. Semantic Cache<br/>(pgvector Lookup)"]
    E -->|HIT| R["Return Response<br/>(Bypass Budget & LLM)"]
    E -->|MISS / BYPASS| F["6. Budget Reserve<br/>(FOR UPDATE Lock)"]
    F --> G["7. Route & Execute<br/>(Retry / CB / Failover)"]
    G --> H["8. Output Guardrails<br/>(JSON Schema + 1 Repair)"]
    H --> I["9. Reconcile / Release<br/>(UsageRecord)"]
    I --> J["10. Cache Store<br/>(Eligible Only)"]
    J --> K["11. Async Trace<br/>(Redis XADD)"]
    R --> K
```

### Routing, Model Resolution & Resilience (`services/gateway/app/routing/`)
- **Auto Resolution:** `ProviderSelector.build_candidate_chain()` resolves `model="auto"` using the team's `routing_policy`, `default_provider`, and active `provider.default_model` (`openai/gpt-5.4-mini`, `gemini/gemini-3.5-flash-lite`).
- **Supported Routing Policies:** `default`, `best_quality` (uses configurable `ROUTING_QUALITY_SCORES`), `cost_optimized` (`gemini` ranked ahead of `openai`), `latency_optimized` (Redis EMA latency), `reliability_first` (`closed` > `half_open` > `open`), `openai_only`, and `gemini_only`.
- **Retries & Failover:** `ResilientExecutor` retries/fails over on `429`, `500`, `502`, `503`, `504`, and timeouts with exponential backoff + jitter and upstream `Retry-After` handling. Non-retryable `4xx` (`400`, `404`, `422`) fail fast without failover.
- **SSE Failover Guarantee:** Cross-provider failover happens **only before the first SSE chunk** is emitted. Mid-stream errors emit a sanitized SSE error payload and `data: [DONE]` without splicing another provider.
- **Chaos Hook:** `X-Tomato-Chaos: fail-provider=<name>` requires valid Bearer auth, never mutates circuit breaker state, and is **hard-disabled when `ENVIRONMENT=production`**.
- **Response Headers:** Emits `X-Tomato-Routing-Policy`, `X-Tomato-Attempts`, `X-Tomato-Fallback-Used`, `X-Tomato-Provider`, `X-Tomato-Model`, and `X-RateLimit-*`.
- **OpenAPI / Swagger DX:** `POST /v1/chat/completions` exposes `BearerAuth` security, clean required/optional metadata (`stream` optional, default `false`), no `additionalProp1` schema clutter (while retaining runtime `extra="allow"`), and 4 Swagger examples (`basic` with explicit `"stream": false`, `streaming`, `tool_calling`, `registered_prompt`).
- **Startup Drift Detection:** Lifespan logs active `providers` default models and warns immediately if any active provider's `default_model` lacks a matching `PricingRegistry` entry.

---

## 5. Control Plane Architecture

Separate FastAPI service (`services/control-plane/app/main.py`, port `8001`) sharing the PostgreSQL schema and Redis instance with the Gateway.

### API Surface

| Domain | Endpoints |
| --- | --- |
| Health | `GET /health`, `GET /health/ready` |
| Teams | `POST /api/teams`, `GET /api/teams`, `GET /api/teams/{team_id}` |
| API Keys | `POST /api/teams/{team_id}/keys`, `GET /api/teams/{team_id}/keys`, `POST /api/teams/{team_id}/keys/{key_id}/revoke`, `PUT /api/teams/{team_id}/keys/{key_id}/limit` |
| Policies | `GET /api/teams/{team_id}/policy`, `PUT /api/teams/{team_id}/policy` |
| Budgets & Usage | `GET /api/teams/budgets/summary`, `GET /api/teams/{team_id}/budget`, `PUT /api/teams/{team_id}/budget`, `GET /api/teams/{team_id}/usage` |
| Semantic Cache | `GET /api/teams/cache/summary`, `GET/PUT /api/teams/{team_id}/cache/config`, `GET /api/teams/{team_id}/cache/entries`, `DELETE /api/teams/{team_id}/cache`, `DELETE /api/teams/{team_id}/cache/{entry_id}`, `POST /api/cache/cleanup` |
| Guardrails | `GET /api/teams/guardrails/summary`, `GET/PUT /api/teams/{team_id}/guardrails` |
| Prompt Registry | `POST/GET /api/teams/{team_id}/prompts`, `GET /api/teams/{team_id}/prompts/{prompt_id}`, `POST/GET /api/teams/{team_id}/prompts/{prompt_id}/versions`, `GET /api/teams/{team_id}/prompts/{prompt_id}/versions/{version_number}`, `POST .../promote` |
| Datasets | `POST/GET /api/teams/{team_id}/datasets`, `GET/PUT/DELETE /api/teams/{team_id}/datasets/{dataset_id}` |
| Evaluations | `POST/GET /api/teams/{team_id}/evaluations`, `GET .../{run_id}`, `GET .../{run_id}/cases`, `POST .../{run_id}/cancel`, `GET .../{run_id}/compare` |
| Observability | `GET /api/teams/{team_id}/observability/{summary,traffic,latency,cost,providers}`, `GET /api/teams/{team_id}/traces`, `GET /api/teams/{team_id}/traces/{request_id}`, `GET /api/observability/{health,queue}`, `POST /api/observability/retention/cleanup` |

### PostgreSQL Aggregation Design
In `services/control-plane/app/observability/service.py`:
- `get_provider_analytics()` computes `COALESCE(selected_provider, 'none')` and `COALESCE(selected_model, requested_model)` once inside a `provider_traces` subquery so PostgreSQL never sees mismatched bind parameters between `SELECT` and `GROUP BY`.
- `get_time_series()` binds a single `bucket_expr` variable (`date_trunc`/`to_char` on PostgreSQL, `strftime` on SQLite).
- `_compute_percentiles()` uses native PostgreSQL `percentile_cont(0.50|0.95|0.99)` (with a bounded SQLite fallback for unit tests).

---

## 6. Refund Resolution Agent Architecture

Standalone FastAPI service (`services/refund-agent/`, port `8002`) modeling a realistic product team using the Tomato AI Gateway.

- **Strict Isolation:** `services/refund-agent/requirements.txt` contains **zero** OpenAI or Gemini SDKs; `app/config.py` accepts **zero** provider API keys. Every LLM turn calls `POST {GATEWAY_URL}/v1/chat/completions` using a dedicated team key (`REFUND_AGENT_API_KEY`).
- **Deterministic Business Policy (`app/policy.py`):** Evaluates order existence, customer ownership, duplicate pending refunds, already-refunded status, payment success, pending orders, configurable eligibility window (`REFUND_WINDOW_DAYS=30`), and remaining refundable balance. The LLM **never** decides eligibility independently.
- **Explicit Tool Allowlist (`tools/registry.py`):** 5 Pydantic-validated tools enforcing ownership on every call:
  1. `get_order_details`
  2. `check_refund_eligibility`
  3. `get_customer_orders`
  4. `create_refund_request` (requires explicit `confirmed: true`; DB row lock / unique `idempotency_key`)
  5. `get_refund_status`
- **Simulated Workflow (`app/service.py`):** No real payment gateway calls occur. Seeded fictional data (`app/seed.py`) provides 5 customers (`CUST-101`–`CUST-105`) and 9 orders (`ORD-1001`–`ORD-1009`) covering delivered, recently delivered, cancelled, pending, partially refunded, already refunded, and out-of-window scenarios. Refund state transitions (`pending → processed|failed`) record immutable `refund_audit_logs` and block double processing.
- **Endpoints:** `GET /health`, `GET /health/ready`, `GET /api/diagnostics`, `GET /api/customers`, `GET /api/customers/{customer_id}/orders`, `GET /api/orders/{order_id}?customer_id=...`, `POST /api/orders/{order_id}/check-eligibility`, `POST /api/orders/{order_id}/refunds`, `GET /api/refunds/{refund_id}?customer_id=...`, `POST /api/refunds/{refund_id}/simulate-processing`, `POST /api/chat`.
- **Service Auth:** All `/api/*` endpoints depend on `require_service_auth` (`X-Service-Token` or `Authorization: Bearer`). When `ENVIRONMENT` is `staging` or `production` and `REFUND_AGENT_SERVICE_TOKEN` is unset, endpoints fail closed with HTTP `503`.

---

## 7. Database Architecture

- **Engine:** PostgreSQL 16 (`pgvector/pgvector:pg16` locally; Render PostgreSQL 16 with `pgvector` on Render), accessed via SQLAlchemy 2.x async (`asyncpg`).
- **URL Normalization:** `database/migrations/env.py`, Gateway, Control Plane, Refund Agent, and Trace Worker normalize `postgres://` and `postgresql://` → `postgresql+asyncpg://` and translate `?sslmode=` → `?ssl=` for `asyncpg` compatibility with managed providers.
- **Migrations (`database/alembic.ini` + `database/migrations/versions/`):** Strictly linear single-head Alembic chain (never relies on `create_all()` in production):

| Revision | Milestone | Tables / Changes Added |
| --- | --- | --- |
| `0001_initial_m1` | M1 | `teams`, `team_policies`, `api_keys` (UUID PKs, FKs, checks, indexes) |
| `0002_m3_budgets` | M3 | `monthly_token_budget`, `daily_spend_limit_inr`, `api_keys.rpm_limit`, `usage_records`, `budget_reservations` |
| `0003_m4_semantic_cache` | M4 | `CREATE EXTENSION IF NOT EXISTS vector`, cache config cols, `semantic_cache_entries` (`vector(1536)` + HNSW cosine index), `cache_metrics` |
| `0004_m5_guardrails` | M5 | Guardrail config cols on `team_policies`, `guardrail_events` (non-sensitive audit log) |
| `0005_m6_prompts_and_evals` | M6 | `prompts`, `prompt_versions`, `eval_datasets`, `eval_dataset_cases`, `eval_runs`, `eval_combination_results`, `eval_case_results` |
| `0006_m7_observability` | M7 | `request_traces` (unique `request_id`, check constraint `ck_request_traces_pricing_status` allowing `configured`/`unconfigured`/`requires_confirmation`) |
| `0007_m8_refund_agent` | M8 | `customers`, `orders`, `order_items`, `refunds` (unique `idempotency_key`), `refund_audit_logs` |

- **Migration Ownership:**
  - **Docker Compose:** Dedicated one-shot `migrate` service (`database/Dockerfile.migrate`) runs `alembic -c /app/database/alembic.ini upgrade head` once before backend services start (`depends_on: migrate: condition: service_completed_successfully`).
  - **Render (Free):** Run once externally via `alembic -c database/alembic.ini upgrade head` using the External Database URL with temporary IP allowlisting (then clear `ipAllowList`).
- **Schema-Aware Readiness:** `/health/ready` on Gateway, Control Plane, and Refund Agent checks both `SELECT 1` and required table presence (`to_regclass`), returning HTTP `503 schema_not_migrated` until migrated.
- **Note on `0001_initial_m1`:** Contains slightly redundant unique constraint + unique index pairs (`teams.slug`, `team_policies.team_id`, `api_keys.key_hash`); valid on PostgreSQL/SQLite and preserved untouched to avoid rewriting migration history.

---

## 8. Redis Usage & Caching Architecture

Redis 7 (`redis:7-alpine` locally; Render Key Value with `maxmemoryPolicy: noeviction` on Render) uses `redis.asyncio` (`redis>=5.2.0,<6.0.0`), supporting both internal `redis://` and TLS `rediss://` URLs.

| Use Case | Key / Stream Pattern | Failure Mode |
| --- | --- | --- |
| Per-API-key RPM sliding-window limiter | `tomato:rl:{api_key_id}` (Sorted Set + atomic Lua) | Configurable `RATE_LIMIT_FAIL_MODE=open` (default) or `closed` (`503 rate_limiter_unavailable`) |
| Distributed circuit breaker | `tomato:cb:*` (state, failure count, `SET NX EX` half-open probe lease, EMA latency) | Fails open on Redis outage |
| Async trace pipeline stream | `tomato:traces` (`XADD MAXLEN ~ TRACE_STREAM_MAXLEN`) | Configurable `TRACE_REDIS_MODE=best_effort` (default) or `strict` (`503 trace_pipeline_unavailable`) |
| Trace dead-letter queue & worker stats | `tomato:traces:dlq`, `tomato:traces:worker_stats` | Retried up to `TRACE_MAX_RETRIES`, then moved to DLQ |

**Note:** Semantic caching does **not** live in Redis — it is stored in PostgreSQL + `pgvector` so vector similarity search, team isolation, and relational cleanup share one persistent store.

---

## 9. AI Provider Integrations & Fallback

Modular `LLMProvider` base interface (`services/gateway/app/providers/base.py`) with two registered adapters (`registry.py`):

| Provider | Adapter | Default Model | Default Reference Pricing (INR / 1M, FX `92.80`) |
| --- | --- | --- | --- |
| OpenAI | `OpenAIProvider` (`AsyncOpenAI`) | `gpt-5.4-mini` | `69.60` in / `417.60` out (`$0.75` / `$4.50` USD) |
| OpenAI (optional) | `OpenAIProvider` | `gpt-5-nano` | `4.64` in / `37.12` out (`$0.05` / `$0.40` USD) |
| Google Gemini | `GeminiProvider` (OpenAI-compatible endpoint) | `gemini-3.5-flash-lite` | `27.84` in / `232.00` out (`$0.30` / `$2.50` USD) |
| Google Gemini (optional) | `GeminiProvider` | `gemini-2.5-flash-lite` | `9.28` in / `37.12` out (`$0.10` / `$0.40` USD) |

- **GPT-5 / o-series Compatibility:** `OpenAIProvider._build_request_kwargs()` automatically maps legacy `max_tokens` → `max_completion_tokens` for `gpt-5*`, `o1*`, `o3*`, and `o4*` models (preferring explicit `max_completion_tokens` if supplied), preserving `temperature`, `tools`, `tool_choice`, and `stream_options={"include_usage": true}`.
- **Gemini Compatibility:** `GeminiProvider` normalizes missing `index` fields on streamed `tool_calls` deltas and standardizes `object`/`role` fields. Streaming chunks may omit `usage`, in which case Gateway labels fallback token counts as `usage_source="estimated"`.
- **Deprecated Models Excluded:** `gpt-4o-mini`, `gpt-4.1-mini`, and retired `gemini-2.0-flash` are intentionally excluded from defaults and `DEFAULT_MODEL_PRICING_JSON`.

---

## 10. Semantic Caching, Guardrails, Prompt Registry & Evaluations

### Semantic Caching (`services/gateway/app/cache/`)
- `EmbeddingService` calls an OpenAI-compatible embeddings endpoint (`text-embedding-3-small`, 1536 dims by default), L2-normalizes vectors, and verifies dimensions.
- `SemanticCacheStore` performs team-scoped `pgvector` `<=>` cosine search filtered by `team_id`, `embedding_model`, `embedding_dim`, `request_fingerprint` (includes prompt ID & version + generation config), and `expires_at > NOW()`.
- Excludes tool calls, unredacted PII, `X-Tomato-No-Cache: true`, multi-turn assistant histories, `temperature > CACHE_MAX_TEMPERATURE`, failed responses, and incomplete streams.
- Cache hits bypass budget reservation, provider calls, retries, circuit breaker updates, and `usage_records`. Estimated savings are isolated in `cache_metrics.estimated_savings_inr`.
- Completed cached responses replay safely as SSE chunks for streaming callers (`sse_replay.py`).

### Guardrails (`services/gateway/app/guardrails/`)
- **PII & Secret Redaction (`pii.py`):** Detects email, Indian mobile, Aadhaar, PAN, Luhn-checked cards, SSN, and API keys/tokens before provider calls and logs. Optional placeholder restoration (`pii_restore_placeholders`) restores only non-secret `EMAIL`/`PHONE_IN` tokens.
- **Blocked Topics (`topics.py`):** `LayeredTopicDetector` combines word-boundary phrase matching with synonym clusters; returns HTTP `400 blocked_topic` before embeddings, cache, budgets, or providers.
- **Prompt Injection (`injection.py`):** Weighted heuristic rules covering instruction overrides, jailbreaks, secret exfiltration, cross-tenant probing, boundary spoofing, and untrusted `<context>`/`<document>` blocks (`block` or `flag` per team).
- **JSON Schema Validation & Single Repair Retry (`schema_validator.py`):** Validates `response_format: json_schema` or `X-Tomato-Json-Schema`. Performs at most **one** repair retry reserved/reconciled separately as `{request_id}_repair`; returns HTTP `422 json_schema_validation_failed` on second failure.

### Prompt Registry (`services/gateway/app/prompts/` + Control Plane)
- Prompts belong to a single team with immutable numbered versions (`draft` / `promoted`). Promoting an earlier version rolls back instantly with zero restarts.
- Callers reference prompts via body `prompt: {name|id, version?, variables}` or `X-Tomato-Prompt-Name` / `X-Tomato-Prompt-Version` headers.
- Single-pass `{{var}}` substitution (no `str.format`/`eval`). User-supplied `variables` are scanned by M5 input guardrails independently of `system`-role templates.

### Evaluations (`services/control-plane/app/evaluations/`)
- Team-isolated datasets (`version` bumped on edit; completed `eval_runs` preserve `dataset_snapshot` even if the dataset is later deleted).
- Runs execute asynchronously via `asyncio.create_task` inside Control Plane (calling Gateway `POST /v1/chat/completions` with `X-Tomato-No-Cache: true` so auth, budgets, routing, and guardrails always apply).
- Requires ≥ 2 distinct models; supports `idempotency_key`, unique `(combination_id, case_index)`, cooperative cancellation, and per-case error isolation.
- Scoring explicitly distinguishes `deterministic` checks from `rubric_heuristic` overlap (never mislabeled as an LLM judge). Cost/tokens pull directly from `usage_records`; unconfigured pricing reports `null` (`unconfigured`), never fabricated `0`.

---

## 11. Observability, Traces & Background Workers

- **Gateway Producer (`services/gateway/app/observability/tracer.py`):** Emits sanitized `TraceEvent` JSON payloads via Redis `XADD` without synchronous PostgreSQL writes. Stores PII category names only — never raw prompts, responses, prompt variables, dataset contents, or credentials.
- **Trace Worker (`services/workers/trace_worker/worker.py`):**
  - Creates consumer group `tomato-trace-workers` (idempotent `BUSYGROUP` handling).
  - Recovers stale unacknowledged messages on restart via `XAUTOCLAIM`.
  - Persists idempotently to `request_traces` (unique `request_id`).
  - Tracks retries in Redis, routes repeated failures to `tomato:traces:dlq`, runs hourly retention cleanup (`TRACE_RETENTION_DAYS`), writes heartbeat metrics (`tomato:traces:worker_stats` + `/tmp/trace_worker_heartbeat`), and shuts down gracefully on `SIGTERM`/`SIGINT`.
- **Eval Runner Worker (`services/workers/eval_runner/`):** Reserved directory for future horizontal extraction; currently runs in-process inside Control Plane.

---

## 12. Authentication, Authorization & Security Boundaries

| Boundary | Mechanism | Enforcement |
| --- | --- | --- |
| Product Team → Gateway | `Authorization: Bearer tmt_<prefix>_<secret>` | Stored strictly as SHA-256 hash; constant-time comparison (`verify_key_hash`); checks `is_active` and `team.status == "active"`; only `key_prefix` exposed in Control Plane |
| Browser → `/api/refund-agent/*` | `HttpOnly; SameSite=Lax; Path=/api` HMAC-SHA256 cookie (`tomato_demo_session`) | Issued by `POST /api/demo-auth/login` against `DEMO_ACCESS_CODE` (SHA-256 + `timingSafeEqual`, brute-force limited `10` / `15` min per IP); fails closed (`503`) if unconfigured; `401` on all 6 endpoints when missing/tampered/expired |
| Next.js Proxy → Refund Agent | Server-only `X-Service-Token` (`REFUND_AGENT_SERVICE_TOKEN`) | Browser `Cookie`, `Authorization`, and `X-Service-Token` headers stripped; strict 6-route allowlist, `^[A-Za-z0-9_-]{1,64}$` ID validation, traversal blocking, `64 KB` max body, strict JSON schema validation, per-client rate limits (`30`/min general, `10`/min `/chat`), `65s` timeout, `redirect: "manual"` |
| Refund Agent → Gateway | Dedicated team API key (`REFUND_AGENT_API_KEY`) | Zero provider SDKs or provider keys in Refund Agent |
| Control Plane Admin APIs | **No built-in user auth / RBAC** | Keep internal or front with auth/network controls before exposing sensitive teams publicly |
| Log Hygiene | Secret-redacting filters in Gateway, Control Plane & Refund Agent | Strips `Bearer ...`, `tmt_*`, `sk-*`, and `AIza*` patterns |
| CORS & Exposure | Explicit `CORS_ORIGINS` (no wildcards) | PostgreSQL and Redis expose no public ports (`ipAllowList: []` on Render, internal bridge in Compose) |
| Production Safety Checks | Fail-fast guards in `config.py` & `main.py` | Gateway rejects `dev-only`/`change-me` `SECRET_KEY` and disables `X-Tomato-Chaos` in `production`; Refund Agent returns `503` if `REFUND_AGENT_SERVICE_TOKEN` is unset in `staging`/`production` |

---

## 13. Deployment Architecture (Docker & Render)

### Local Development (`docker-compose.yml`)
- 1 one-shot `migrate` container (`database/Dockerfile.migrate`) + 7 long-running services (`postgres`, `redis`, `gateway`, `control-plane`, `trace-worker`, `refund-agent`, `frontend`) on internal bridge network `tomato_internal`.
- Named volumes `postgres_data` and `redis_data` persist state across restarts.
- Published host ports: `3000` (frontend), `8000` (gateway), `8001` (control-plane), `8002` (refund-agent). PostgreSQL, Redis, and Trace Worker publish **no** host ports.

### Zero-Cost Render Blueprint (`render.yaml`, `region: oregon`)

```mermaid
flowchart TB
    User["User Browser"] --> FE["tomato-frontend<br/>(Web Service, free)"]
    FE -->|"Server-side proxy<br/>+ X-Service-Token"| RA["tomato-refund-agent<br/>(Web Service, free)"]
    FE -->|"Public HTTPS"| CP["tomato-control-plane<br/>(Web Service, free)"]
    FE -->|"Public HTTPS"| GW["tomato-gateway<br/>(Web Service, free)"]
    RA -->|"Public HTTPS GATEWAY_URL"| GW
    CP -->|"Public HTTPS GATEWAY_URL"| GW

    GW --> PG[("tomato-postgres<br/>(PostgreSQL 16, free, private)")]
    CP --> PG
    RA --> PG
    GW --> RD[("tomato-redis<br/>(Key Value, free, private)")]
    CP --> RD

    TW["tomato-trace-worker<br/>(DISABLED — starter ~$7/mo)"] -.->|"Uncomment to enable"| RD
    TW -.-> PG
```

- All 6 active resources use `plan: free` ($0/mo Render base cost; LLM tokens billed separately).
- Backend Dockerfiles bind `0.0.0.0:${PORT:-<default>}` so Render's injected `$PORT` works with no hardcoded overrides in `render.yaml`.
- Web services use liveness `healthCheckPath: /health` (frontend `/`) so initial deploys succeed before one-time Alembic migrations run.
- `tomato-postgres` and `tomato-redis` enforce `ipAllowList: []` (private only).
- `tomato-trace-worker` is commented out (Render offers no free Background Workers); `TRACE_REDIS_MODE=best_effort` keeps Gateway healthy.
- Full runbook: [docs/RENDER_DEPLOYMENT.md](docs/RENDER_DEPLOYMENT.md).

---

## 14. Environment Variable Reference

Names and purposes only — **never commit `.env` or actual values**. Copy `.env.example` to `.env` for local runs; use Render Dashboard (`sync: false`) or `generateValue: true` in production.

| Category | Variable Names | Scope / Notes |
| --- | --- | --- |
| Core & Security | `ENVIRONMENT`, `LOG_LEVEL`, `SECRET_KEY`, `TOMATO_EVAL_MODE`, `CORS_ORIGINS` | `TOMATO_EVAL_MODE=false` in production |
| Database | `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `DATABASE_URL`, `DB_POOL_SIZE`, `DB_MAX_OVERFLOW` | Auto-normalized to `postgresql+asyncpg://` + `ssl=` |
| Redis | `REDIS_URL`, `REDIS_TIMEOUT_SECONDS` | Supports `redis://` and TLS `rediss://` |
| LLM Providers | `DEFAULT_PROVIDER`, `OPENAI_API_KEY`, `OPENAI_MODEL`, `OPENAI_BASE_URL`, `OPENAI_TIMEOUT_SECONDS`, `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_BASE_URL`, `GEMINI_TIMEOUT_SECONDS` | Never pass to Frontend or Refund Agent |
| Routing & CB | `ROUTING_FALLBACK_ENABLED`, `ROUTING_MAX_RETRIES`, `ROUTING_RETRY_BASE_DELAY_SECONDS`, `ROUTING_RETRY_MAX_DELAY_SECONDS`, `ROUTING_QUALITY_SCORES`, `CIRCUIT_BREAKER_ENABLED`, `CIRCUIT_BREAKER_FAILURE_THRESHOLD`, `CIRCUIT_BREAKER_RECOVERY_TIMEOUT_SECONDS`, `CIRCUIT_BREAKER_HALF_OPEN_SUCCESS_THRESHOLD`, `CIRCUIT_BREAKER_KEY_PREFIX`, `CHAOS_HOOK_ENABLED` | `CHAOS_HOOK_ENABLED` ignored in production |
| Budgets & Limits | `RATE_LIMIT_ENABLED`, `RATE_LIMIT_KEY_PREFIX`, `RATE_LIMIT_FAIL_MODE`, `BUDGET_ENFORCEMENT_ENABLED`, `BUDGET_RESERVATION_TTL_SECONDS`, `DEFAULT_COMPLETION_TOKEN_RESERVE`, `MODEL_PRICING_JSON` | `MODEL_PRICING_JSON` must cover all active default models |
| Semantic Cache | `SEMANTIC_CACHE_ENABLED`, `EMBEDDING_API_KEY`, `EMBEDDING_BASE_URL`, `EMBEDDING_MODEL`, `EMBEDDING_DIMENSIONS`, `EMBEDDING_TIMEOUT_SECONDS`, `CACHE_DEFAULT_TTL_SECONDS`, `CACHE_DEFAULT_SIMILARITY_THRESHOLD`, `CACHE_TOP_K`, `CACHE_MAX_TEMPERATURE` | `EMBEDDING_API_KEY` falls back to `OPENAI_API_KEY` |
| Evals | `GATEWAY_URL`, `EVAL_REQUEST_TIMEOUT_SECONDS`, `EVAL_GATEWAY_API_KEY` | Used by Control Plane eval runner |
| Observability | `TRACE_ENABLED`, `TRACE_STREAM_KEY`, `TRACE_STREAM_MAXLEN`, `TRACE_DLQ_KEY`, `TRACE_CONSUMER_GROUP`, `TRACE_REDIS_MODE`, `TRACE_BATCH_SIZE`, `TRACE_MAX_RETRIES`, `TRACE_CLAIM_IDLE_MS`, `TRACE_RETENTION_DAYS`, `TRACE_HEARTBEAT_FILE` | `TRACE_REDIS_MODE=best_effort` default |
| Refund Agent | `REFUND_AGENT_PORT`, `REFUND_AGENT_URL`, `REFUND_AGENT_API_KEY`, `REFUND_AGENT_MODEL`, `REFUND_AGENT_PROMPT_NAME`, `REFUND_AGENT_USE_PROMPT_REGISTRY`, `REFUND_AGENT_SERVICE_TOKEN`, `REFUND_AGENT_SEED_ON_STARTUP`, `REFUND_WINDOW_DAYS` | `REFUND_AGENT_URL` & `REFUND_AGENT_SERVICE_TOKEN` are **server-only** on Frontend |
| Frontend & Demo Auth | `FRONTEND_PORT`, `FRONTEND_API_URL`, `NEXT_PUBLIC_CONTROL_PLANE_URL`, `NEXT_PUBLIC_GATEWAY_URL`, `DEMO_ACCESS_CODE`, `DEMO_SESSION_SECRET`, `REFUND_AGENT_PROXY_RPM`, `REFUND_AGENT_CHAT_RPM` | Never prefix secrets with `NEXT_PUBLIC_` |

---

## 15. API Communication Flows

### A. Chat Completion with Fallback, Budgets & Async Trace

```mermaid
sequenceDiagram
    participant C as Product Team
    participant GW as Gateway (:8000)
    participant RD as Redis
    participant PG as PostgreSQL + pgvector
    participant OA as OpenAI (Primary)
    participant GM as Gemini (Fallback)

    C->>GW: POST /v1/chat/completions (Bearer tmt_..., model="auto")
    GW->>PG: Lookup ApiKey by SHA-256 hash + TeamPolicy
    GW->>RD: Atomic Lua sliding-window RPM check
    GW->>GW: Resolve prompt (optional) + Input guardrails (PII/topic/injection)
    GW->>PG: Semantic cache lookup (pgvector cosine)
    alt Cache HIT
        GW->>RD: XADD tomato:traces (cache_outcome=hit, best_effort)
        GW-->>C: 200 OK (cached JSON or SSE replay, no budget charge)
    else Cache MISS / BYPASS
        GW->>PG: SELECT ... FOR UPDATE + reserve max INR/tokens
        GW->>OA: Chat completion attempt
        OA-->>GW: 429 / 503 / Timeout
        GW->>RD: Record failure in circuit breaker
        GW->>GM: Failover chat completion
        GM-->>GW: 200 OK + usage tokens
        GW->>GW: Output guardrails (+ at most 1 JSON schema repair)
        GW->>PG: Idempotently reconcile BudgetReservation + insert UsageRecord
        GW->>PG: Store eligible response embedding (no PII/tools)
        GW->>RD: XADD tomato:traces (sanitized metadata)
        GW-->>C: 200 OK (X-Tomato-Fallback-Used: true)
    end
```

### B. Authenticated Refund Agent Turn (via Next.js Proxy)

```mermaid
sequenceDiagram
    participant U as Browser (/refund-agent)
    participant NX as Next.js Proxy (/api/refund-agent)
    participant RA as Refund Agent (:8002)
    participant GW as Gateway (:8000)
    participant PG as PostgreSQL

    U->>NX: POST /api/demo-auth/login { passcode }
    NX-->>U: 200 OK + Set-Cookie: tomato_demo_session (HttpOnly HMAC)
    U->>NX: POST /api/refund-agent/chat (+ cookie)
    NX->>NX: Verify cookie + rate limit (10/min) + validate JSON body
    NX->>RA: POST /api/chat (X-Service-Token, stripped cookies)
    RA->>GW: POST /v1/chat/completions (Bearer REFUND_AGENT_API_KEY, tools)
    GW-->>RA: tool_calls: check_refund_eligibility
    RA->>PG: Deterministic eligibility query (ownership enforced)
    RA->>GW: Tool result message
    GW-->>RA: Final assistant explanation + confirmation prompt
    RA-->>NX: Reply + tool_executions + gateway_request_ids
    NX-->>U: 200 OK (no tokens leaked)
```

---

## 16. Current Limitations, Trade-Offs & Future Improvements

### Known Limitations & Technical Debt
1. **No Control Plane Admin Auth / RBAC:** Control Plane endpoints rely on network isolation locally and remain unauthenticated in the initial Blueprint; add JWT/OIDC RBAC before exposing sensitive multi-team production deployments.
2. **In-Memory Proxy Rate Limiter:** `frontend/src/lib/demo-auth.ts` enforces per-instance sliding-window limits — sufficient for a single `plan: free` Render Web Service, but should move to Redis if scaled horizontally.
3. **Free-Tier Render Constraints:** Web services sleep after 15 min idle (~50s cold start); 750 shared free instance-hours/month; **free PostgreSQL expires after 30 days** (1 GB disk); **free Key Value is ~25 MB RAM** with `noeviction` (consider lowering `TRACE_STREAM_MAXLEN` from `50000` when `tomato-trace-worker` is disabled).
4. **No Free Background Worker on Render:** `tomato-trace-worker` is disabled in `render.yaml`, so M7 Observability charts stay empty in the $0 deployment (Gateway remains healthy via `TRACE_REDIS_MODE=best_effort`).
5. **Evaluation Runner In-Process:** Control Plane runs evaluations via `asyncio.create_task` rather than a separate worker (`services/workers/eval_runner/` is reserved).
6. **Heuristic Guardrails & Rubric Scorer:** Regex/rule-based PII, topic, and prompt-injection checks provide defense-in-depth, not guaranteed immunity against adversarial attacks. `rubric_heuristic` uses keyword overlap, not an LLM judge.
7. **Live Verification Boundaries:** Automated CI/local test suites use SQLite (`aiosqlite`), in-memory Redis fakes, and mocked LLM clients (with real PostgreSQL `GROUP BY` and Alembic DDL checks verified separately against Docker PostgreSQL 16). Live OpenAI/Gemini API calls require user-supplied credentials, and live Render deployment verification is external to this repository.
8. **Dependency & Environment Notes:** Frontend runs `next@15.5.31` (upgraded from `15.2.4` to resolve CVE-2025-66478 / CVSS 10.0); 2 transitive advisories remain in `postcss <=8.5.22` (fixing requires a breaking jump to Next 16). `recharts@2.15.4` is pinned (v3 available). Docker images target `python:3.12-slim`.
9. **Placeholder Settings Page:** `/settings` currently displays `MilestonePlaceholder`; all settings are managed in their dedicated feature pages (`/teams`, `/budgets`, `/cache`, `/guardrails`).

### Recommended Next Improvements
- Add OIDC / RBAC authentication and audit logging to Control Plane APIs.
- Extract M6 evaluation execution into `services/workers/eval_runner/` using Redis Streams.
- Back the Next.js proxy rate limiter with Redis for multi-replica deployments.
- Add optional LLM-as-a-Judge evaluation scoring clearly separated from deterministic scores.
- Upgrade Render PostgreSQL, Key Value, and `tomato-trace-worker` to paid persistent tiers for long-running production workloads.
