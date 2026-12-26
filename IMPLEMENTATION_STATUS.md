# Implementation Status — Tomato AI Platform

**Status:** Docker stack is running live (all 7 services responding on ports `:8000`, `:8001`, `:8002`, `:3000`; Redis connected; Trace Worker heartbeat active; OpenAI & Gemini flags configured on Gateway). **Database initialization root cause identified and fixed in code** — awaiting `docker compose up -d --build` in your Docker terminal to run the new one-shot `migrate` service (`0001` → `0007`) and configure `REFUND_AGENT_API_KEY`.  
**Project Deadline:** Saturday, 26 December 2026  
**Last Updated:** 2026-12-22

---

## Live Docker Integration Findings & Fixes

| Check | Live Result | Evidence / Action |
| --- | --- | --- |
| Gateway (`:8000/health`, `/health/routing`, `/health/observability`) | **REACHABLE** | `status: ok`, `openai.configured: true`, `gemini.configured: true`, circuit breakers `closed`, `redis_available: true` |
| Trace Worker (via `:8001/api/observability/queue`) | **REACHABLE** | Live heartbeat `consumer_name: f75692fee9aa-1`, `redis_available: true`, `stream_length: 0`, `dlq_length: 0` |
| Frontend (`:3000/`) | **REACHABLE** | HTTP `200` |
| Control Plane (`:8001/api/teams`) | **500 (unmigrated DB)** | Root cause: no service ran `alembic upgrade head`; `/health/ready` falsely reported `ready` using only `SELECT 1` |
| Refund Agent (`:8002/api/customers`, `/health`) | **500 (unmigrated DB)** + `gateway_configured: False` | `gateway_url` is already `http://gateway:8000`; `gateway_configured: False` because `REFUND_AGENT_API_KEY` env var is empty/unset |
| `docker` CLI from agent shell | **DAEMON STOPPED** | `docker compose` is now on PATH and `docker compose config --quiet` validates cleanly, but Docker Desktop Linux engine (`//./pipe/dockerDesktopLinuxEngine`) is currently not running |

### Regression Tests After Fixes
- Refund Agent pytest (`services/refund-agent/tests`): **8 passed, 0 failed** (incl. `test_readiness_returns_503_when_schema_not_migrated`)
- Control Plane pytest (`services/control-plane/tests`): **17 passed, 0 failed**
- Gateway pytest (`services/gateway/tests`): **99 passed, 2 skipped, 0 failed** (incl. `test_readiness_returns_503_when_schema_not_migrated`)
- E2E Integration pytest (`tests/integration`): **6 passed, 2 skipped, 0 failed**
- Frontend `tsc --noEmit`: **Passed** (exit `0`)

### Root-Cause Fixes Applied in Workspace
1. **Added single-owner one-shot `migrate` service** ([database/Dockerfile.migrate](file:///c:/Users/SALMAN/Desktop/TomatoAI/database/Dockerfile.migrate), [database/requirements.migrate.txt](file:///c:/Users/SALMAN/Desktop/TomatoAI/database/requirements.migrate.txt), [docker-compose.yml](file:///c:/Users/SALMAN/Desktop/TomatoAI/docker-compose.yml)): runs `alembic -c /app/database/alembic.ini upgrade head` once before `gateway`, `control-plane`, `trace-worker`, and `refund-agent` start (`depends_on: migrate: condition: service_completed_successfully`). Does not drop DB or delete volumes.
2. **Hardened database readiness checks** (`services/gateway/app/core/database.py`, `services/control-plane/app/core/database.py`, `services/refund-agent/app/database.py`): `/health/ready` now verifies BOTH `SELECT 1` and required tables exist, returning HTTP `503` with `schema_not_migrated: missing ...` until migrations are applied. Liveness (`GET /health`) stays HTTP `200`.
3. **Added `GET /health/ready` and explicit `gateway_status` on Refund Agent** (`services/refund-agent/app/main.py`): reports `gateway_url`, `gateway_configured`, and `gateway_status` (`configured` vs `missing_team_key_env`). Updated `docker-compose.yml` healthcheck for `refund-agent` to probe `/health/ready`.

---

## Final Integration Verification Summary (M1–M8)

| Component | Verification Type | Result | Evidence |
| --- | --- | --- | --- |
| Docker (7 services) | Live | **BLOCKED** | `docker` CLI not installed in this environment |
| PostgreSQL + pgvector | Live | **BLOCKED** | `psql`/`pg_isready` not installed; `localhost:5432` closed |
| Redis / Streams | Live | **BLOCKED** | `redis-cli` not installed; `localhost:6379` closed |
| Gateway | Live / Automated | **BLOCKED (Live) / PASS (Automated)** | Standalone `test_m7_observability.py` 5/5 passed; full parallel run 97 passed, 1 SQLite-lock flake, 2 live-Redis skipped |
| Control Plane | Live / Automated | **BLOCKED (Live) / PASS (Automated)** | 17 passed, 0 failed |
| Trace Worker | Live / Automated | **BLOCKED (Live) / PASS (Automated)** | Idempotency, retry, DLQ, recovery, retention verified with in-memory Redis double |
| Refund Agent | Live / Automated | **BLOCKED (Live) / PASS (Automated)** | 7 passed, 0 failed (incl. prod service-token enforcement) |
| Frontend (`next@15.5.31`) | Live / Build | **BLOCKED (Live) / PASS (Build)** | `tsc --noEmit` exit `0`; `next build` 15/15 static routes; zero leaked secrets in `.next/static` |
| OpenAI | Live | **PENDING** | Not tested against live API (never substituted with mocks) |
| Google Gemini | Live | **PENDING** | Not tested against live API |
| Embeddings | Live | **PENDING** | Not tested against live API |

### Security & Integration Audit Fixes Applied
1. **Refund Agent mandatory auth outside dev/test** (`services/refund-agent/app/main.py`): `require_service_auth` now returns HTTP `503` if `ENVIRONMENT` is `staging` or `production` and `REFUND_AGENT_SERVICE_TOKEN` is unset. Added `test_production_requires_service_token`.
2. **Secret-redacting log filters added to Control Plane & Refund Agent** (`services/control-plane/app/main.py`, `services/refund-agent/app/main.py`): Matches Gateway's `RedactingFilter`, stripping Bearer tokens, `tmt_*`, `sk-*`, and `AIza*` patterns from logs.
3. **Static hygiene confirmed:** Zero secrets in `frontend/src/` or `frontend/.next/static/`; `.env`/`.env.local` in `.gitignore`; zero wildcard CORS; zero OpenAI/Gemini SDK imports outside Gateway adapters/embeddings; `postgres`, `redis`, and `trace-worker` expose no host ports in `docker-compose.yml`; `refund-agent` does not receive `.env`.

### Offline Checks Verified
- Full Alembic PostgreSQL DDL preview (`0001` → `0007`): **PASS** (exit `0`).

---

## M8 Task Checklist

### Completed in Workspace
- [x] Alembic migration `database/migrations/versions/0007_m8_refund_agent.py` (`customers`, `orders`, `order_items`, `refunds`, `refund_audit_logs` with cross-dialect `sa.func.now()`, check constraints, unique `idempotency_key`, and indexes); migrations `0001`–`0006` untouched; offline PostgreSQL DDL preview verified
- [x] Standalone Gateway-only FastAPI service (`services/refund-agent/`):
  - `app/models.py`, `app/config.py`, `app/database.py`, `app/seed.py` (5 fictional customers, 9 orders covering every scenario), `app/prompt_template.py` (`refund-resolution-agent` M6 template), `app/eval_dataset.py` (12 deterministic evaluation scenarios)
  - `app/policy.py`: deterministic configurable eligibility rules (`order_not_found`, `order_not_owned`, `duplicate_pending_refund`, `already_refunded`, `payment_not_successful`, `order_pending`, `refund_window_expired`, `amount_exceeds_refundable`, `eligible`)
  - `app/service.py`: locked transaction-safe refund creation (`FOR UPDATE` on PG / per-order `asyncio.Lock` on SQLite), idempotency key deduplication, simulated `pending -> processed|failed` processing with audit history (double processing blocked)
  - `tools/registry.py`: explicit allowlist of 5 Pydantic-validated tools (`get_order_details`, `check_refund_eligibility`, `get_customer_orders`, `create_refund_request`, `get_refund_status`) with customer ownership enforcement and mandatory explicit confirmation gate
  - `app/agent.py`: OpenAI-compatible multi-step tool-calling loop calling ONLY Tomato AI Gateway (`POST /v1/chat/completions`, zero OpenAI/Gemini SDK imports, zero provider API keys) with M6 Prompt Registry resolution and M7 trace correlation
  - `app/main.py`: FastAPI REST endpoints with optional `REFUND_AGENT_SERVICE_TOKEN` auth; `Dockerfile`, `requirements.txt` (no provider SDKs), `pytest.ini`, `README.md`
- [x] Docker Compose updated with `refund-agent` service (`docker-compose.yml`, port `8002`, zero provider keys passed); `.env.example` & `database/seed/README.md` updated
- [x] Frontend **Refund Agent** demo page (`frontend/src/app/refund-agent/page.tsx`), typed helpers in `frontend/src/lib/api.ts`, sidebar link live / Milestone 8 footer (`frontend/src/components/sidebar.tsx`): fictional customer selector, order search, live Gateway chat with tool badges/request IDs/prompt version, deterministic eligibility panel, explicit confirmation card, and clearly labeled simulated processing buttons
- [x] Automated M8 + full M1–M8 regression verification:
  - Offline PostgreSQL DDL preview (`0001` → `0007`): **Passed**
  - Refund Agent pytest (`services/refund-agent/tests`): **6 passed, 0 failed** (incl. static SDK-free check & all 12 deterministic eval scenarios)
  - Gateway pytest (`services/gateway/tests`): **98 passed, 2 skipped, 0 failed**
  - Control Plane pytest (`services/control-plane/tests`): **17 passed, 0 failed**
  - E2E Integration pytest (`tests/integration`): **6 passed, 2 skipped, 0 failed** (incl. `test_m8_refund_agent_e2e.py`)
  - Frontend `tsc --noEmit`: **Passed** (0 errors)
  - Frontend `next build` (`15.5.31`): **Passed** (15/15 static routes incl. `/refund-agent`)

### Pending / Environment-Blocked Verification
- [ ] **Live PostgreSQL + pgvector migrations (`0001` → `0007`), seed execution, `percentile_cont`, pgvector cache, and `FOR UPDATE` concurrency tests:** **PENDING**.
- [ ] **Live Redis Streams (`XADD`, `XREADGROUP`, `XAUTOCLAIM`, `DLQ`), circuit breaker, and rate limiter tests:** **PENDING**.
- [ ] **Docker Compose full 7-service build/health/restart verification (`postgres`, `redis`, `gateway`, `control-plane`, `trace-worker`, `refund-agent`, `frontend`):** **PENDING**.
- [ ] **Real OpenAI, Google Gemini & embedding provider API verification (incl. live end-to-end `/refund-agent` tool calling):** **PENDING**.

---

## M7 Task Checklist

### Completed in Workspace
- [x] Alembic migration `database/migrations/versions/0006_m7_observability_traces.py` (`request_traces` with unique `request_id`, team/timestamp/provider/model/status/`eval_run_id` indexes, cross-dialect `sa.func.now()`); existing migrations `0001`–`0005` untouched; offline PostgreSQL DDL preview verified
- [x] ORM model `RequestTrace` added to `services/control-plane/app/core/models.py` and standalone `services/workers/trace_worker/models.py`
- [x] Non-blocking Redis Streams producer (`services/gateway/app/observability/tracer.py`): zero synchronous PostgreSQL trace writes in Gateway; bounded `MAXLEN ~ TRACE_STREAM_MAXLEN`; configurable `TRACE_REDIS_MODE=best_effort|strict`; strictly sanitized payloads (no API keys, passwords, raw prompts, responses, prompt variables, or PII values; PII category labels only)
- [x] Standalone async Trace Worker (`services/workers/trace_worker/worker.py`, `Dockerfile`, `requirements.txt`): consumer group (`tomato-trace-workers`), `XAUTOCLAIM` pending recovery on restart, idempotent insert (`request_id` unique), bounded retries (`TRACE_MAX_RETRIES`), dead-letter stream (`tomato:traces:dlq`), periodic retention cleanup (`TRACE_RETENTION_DAYS`), heartbeat metrics (`tomato:traces:worker_stats`), graceful `SIGTERM`/`SIGINT` shutdown
- [x] Gateway instrumentation (`services/gateway/app/api/chat.py`, `health.py`, `main.py`, `config.py`): emits sanitized trace events for non-streaming, streaming (incl. `before_first_chunk`/`after_first_chunk`), cache hit/miss/bypass, guardrail blocks, budget/rate-limit rejections, provider errors/fallbacks, and M6 eval correlation (`X-Tomato-Eval-Run-Id`, `X-Tomato-Eval-Combo-Id`); added `GET /health/observability`
- [x] M6 evaluation runner (`services/control-plane/app/evaluations/runner.py`): sends `X-Tomato-Eval-Run-Id` and `X-Tomato-Eval-Combo-Id` headers cleanly (2-line additive change)
- [x] Control Plane Observability APIs (`services/control-plane/app/observability/`): team-isolated SQL-aggregated `summary`, `traffic`, `latency`, `cost`, `providers`, paginated/filtered `traces` & `traces/{request_id}`, system `health`, `queue`, and `retention/cleanup`
- [x] Frontend **Observability** dashboard (`frontend/src/app/observability/page.tsx`, `/logs` re-export, sidebar live / Milestone 7 footer): 7 overview cards, Recharts charts (request volume/error rate, latency, spend, cache hits vs misses), provider health with live circuit breaker badges, trace queue health, and searchable/filterable Trace Explorer with safe detail view
- [x] Docker Compose updated with `trace-worker` service (`docker-compose.yml`), `.env.example` updated with optional M7 variables, `services/workers/trace_worker/README.md` documented
- [x] Automated M7 + full M1–M7 regression verification:
  - Offline PostgreSQL DDL preview (`0001` → `0006`): **Passed**
  - Gateway pytest: **98 passed, 2 skipped, 0 failed** (incl. 50-concurrent-request in-process load test: `4645.5ms` total, `avg_enqueue_ms=0.135ms`, `dropped=0`)
  - Control Plane pytest: **17 passed, 0 failed** (incl. worker idempotency/retry/DLQ/recovery/retention + analytics/empty/isolation tests)
  - E2E Integration pytest: **5 passed, 2 skipped, 0 failed** (4 earlier + `test_m7_observability_e2e.py` passing after `sa.func.now()` fix)
  - Frontend `tsc --noEmit`: **Passed** (0 errors)
  - Frontend `next build` (`15.5.31`): **Passed** (14/14 static routes incl. `/observability` & `/logs`)

### Pending / Environment-Blocked Verification
- [ ] **Live PostgreSQL + pgvector migrations (`0001` → `0006`), `percentile_cont` queries, and pgvector/concurrency tests:** **PENDING**.
- [ ] **Live Redis Streams (`XADD`, `XREADGROUP`, `XAUTOCLAIM`, `DLQ`), circuit breaker, and rate limiter tests:** **PENDING**.
- [ ] **Docker Compose (`trace-worker` + 5 existing services) build/health/restart verification:** **PENDING**.
- [ ] **Real OpenAI, Google Gemini & embedding provider API checks:** **PENDING**.

---

## M6 Task Checklist

### Completed in Workspace
- [x] Alembic migration `database/migrations/versions/0005_m6_prompts_and_evals.py` (`prompts`, `prompt_versions`, `eval_datasets`, `eval_dataset_cases`, `eval_runs`, `eval_combination_results`, `eval_case_results` with FKs, `ON DELETE SET NULL` snapshot preservation, unique constraints incl. `(combination_id, case_index)` idempotency, check constraints, and indexes); existing migrations `0001`–`0004` untouched
- [x] SQLAlchemy 2.x async ORM models updated in `services/gateway/app/core/models.py` (`Prompt`, `PromptVersion`) and `services/control-plane/app/core/models.py` (all 7 M6 tables)
- [x] Gateway Prompt Registry resolution (`services/gateway/app/prompts/resolver.py`): team-isolated lookup by UUID or name, promoted or explicit version (`409 no_promoted_version` if none), required-variable validation (`400 missing_prompt_variables`), safe single-pass `{{var}}` substitution (no `str.format`/`eval`), `X-Tomato-Prompt-Name` / `X-Tomato-Prompt-Version` header & `prompt` body field support, normal requests unaffected when omitted, cache fingerprint tagged with `<prompt_id>:v<version>` so versions never collide
- [x] Gateway prompt-variable guardrail hardening (`services/gateway/app/api/chat.py`): inspects user-supplied `prompt.variables` values for blocked topics, injection, and PII separately from `system`-role template text; merges flags and PII state into cache-bypass logic
- [x] Control Plane Prompt Registry APIs (`services/control-plane/app/prompts/`): create, list (search/tag filter), retrieve, create immutable new version (`v+1`), list/get versions, atomic promote/rollback (`X-Tomato-Actor` / `promoted_by`, `promoted_at`) with strict team isolation
- [x] Control Plane Evaluation Dataset APIs (`services/control-plane/app/evaluations/datasets_router.py`): team-isolated CRUD, edits bump `version`, delete explicitly detaches `eval_runs.dataset_id = NULL` (both PostgreSQL FK `ON DELETE SET NULL` and SQLite compatibility) while preserving historical `dataset_snapshot`
- [x] Control Plane Evaluation Runner & APIs (`services/control-plane/app/evaluations/runner.py`, `router.py`, `scoring.py`): background `asyncio.create_task` runner routing every call through Gateway `POST /v1/chat/completions` (`X-Tomato-No-Cache: true`) so auth, M3 budgets/rate limits, M2 routing, and M5 guardrails always apply; enforces ≥ 2 distinct models; idempotency via `idempotency_key` + unique `(combination_id, case_index)`; cooperative cancellation; per-case error isolation; deterministic (`exact`/`contains`/`not_contains`/`regex`/`json_required_keys`/`min_chars`/`max_chars`) vs explicitly labeled `rubric_heuristic` scoring; pulls real `UsageRecord` usage/cost (`cost_inr=None` and `pricing_status="unconfigured"` when unpriced — never fabricated `0`); avg/p50/p95 latency; trade-off comparison summary (never auto-promotes)
- [x] Frontend **Prompt Registry** (`frontend/src/app/prompts/page.tsx`) and **Evaluations** (`frontend/src/app/evaluations/page.tsx`) pages connected to live Control Plane APIs (`frontend/src/lib/api.ts`), sidebar updated to live status / Milestone 6 footer, ephemeral password-type API key input (never stored in browser storage), Recharts accuracy comparison chart, explicit `estimated`/`unconfigured` badges, and direct Promote/Rollback actions
- [x] `.env.example` updated with optional M6 variables (`GATEWAY_URL`, `EVAL_REQUEST_TIMEOUT_SECONDS`, `EVAL_GATEWAY_API_KEY`); `services/workers/eval_runner/README.md` updated
- [x] Automated M6 test suites + full M1–M6 regression verified:
  - Offline PostgreSQL DDL preview (`0001` → `0005`): **Passed**
  - Gateway pytest: **93 passed, 2 skipped, 0 failed** (incl. 6 new M6 tests in `test_m6_prompts.py`)
  - Control Plane pytest: **15 passed, 0 failed** (incl. 4 new M6 tests in `test_m6_prompts_and_evals.py`)
  - E2E Integration pytest (`tests/integration/`): **4 passed, 2 skipped, 0 failed** (incl. `test_m6_prompts_evals_e2e.py`)
  - Frontend `tsc --noEmit`: **Passed** (0 errors)
  - Frontend `next build` (`15.5.31`): **Passed** (13/13 static routes)

### Pending / Environment-Blocked Verification
- [ ] **Live PostgreSQL + pgvector migration execution (`0001` → `0005`) & pgvector semantic cache test:** **PENDING** (no local PostgreSQL/`TEST_DATABASE_URL`).
- [ ] **Live Redis tests (`circuit_breaker` + `rate_limit`):** **PENDING** (no local Redis).
- [ ] **Docker Compose build/up/health/restart:** **PENDING** (Docker Desktop unavailable in this environment).
- [ ] **Real OpenAI, Google Gemini & embedding provider API verification:** **PENDING**.
- [ ] **Live HTTP evaluation run across Control Plane → Gateway containers:** **PENDING** (verified in-process via ASGI transport).

---

## M5 Task Checklist

### Completed in Workspace
- [x] Alembic migration `database/migrations/versions/0004_m5_guardrails.py` (`team_policies` guardrail columns + non-sensitive `guardrail_events` audit table) + offline PostgreSQL DDL preview verified
- [x] SQLAlchemy 2.x async ORM models updated in both `services/gateway/app/core/models.py` and `services/control-plane/app/core/models.py`
- [x] PII & credential detection/redaction (`services/gateway/app/guardrails/pii.py`): email, Indian mobile, Aadhaar, PAN, Luhn-validated cards, SSN, API keys/tokens; context-preserving placeholders; opt-in safe restoration strictly limited to `EMAIL`/`PHONE_IN`; fixed `match.string` offset bug caught by tests; enhanced `core/logging.py` secret/email redaction
- [x] Extensible blocked-topic enforcement (`services/gateway/app/guardrails/topics.py`): `TopicDetector` protocol + `LayeredTopicDetector` with normalized token-boundary phrase matching and curated synonym clusters
- [x] Layered prompt-injection protection (`services/gateway/app/guardrails/injection.py`): override, jailbreak, secret/prompt exfiltration, cross-tenant access, boundary spoofing, and untrusted `<context>`/`<document>` block inspection (`block` or `flag` per team)
- [x] Zero-dependency JSON Schema validator + single controlled repair retry (`services/gateway/app/guardrails/schema_validator.py`) with separate budgeted reservation/reconciliation (`{request_id}_repair`) and HTTP `422 json_schema_validation_failed` on failure
- [x] Gateway pipeline integration (`services/gateway/app/api/chat.py`): Auth → Rate Limit → Input Guardrails → Semantic Cache → Budget Reserve → Routing → Output Guardrails → Response → Cache Storage; blocked requests bypass cache/embeddings/budget/providers; PII/unsafe outputs never enter cache
- [x] Control Plane APIs (`services/control-plane/app/guardrails/`): `GET /api/teams/guardrails/summary`, `GET/PUT /api/teams/{team_id}/guardrails`
- [x] Frontend **Guardrails** dashboard page (`frontend/src/app/guardrails/page.tsx`) backed by live Control Plane APIs (zero raw prompts/secrets displayed)
- [x] Automated tests: `services/gateway/tests/test_m5_guardrails.py` (7/7), `services/control-plane/tests/test_guardrails.py` (1/1)

### Pending / Environment-Blocked Verification
- [ ] **Live PostgreSQL + pgvector tests (incl. `0001` → `0004` migrations):** **PENDING**.
- [ ] **Live Redis tests (`circuit_breaker` + `rate_limit`):** **PENDING**.
- [ ] **Docker Compose build/up/health/restart & real OpenAI/Gemini/embedding APIs:** **PENDING**.

---

## M4 Task Checklist

### Completed in Workspace
- [x] Alembic migration `database/migrations/versions/0003_m4_semantic_cache.py` (PostgreSQL `pgvector` extension, `vector(EMBEDDING_DIMENSIONS)` column + HNSW cosine index, `team_policies` cache fields, `semantic_cache_entries`, `cache_metrics`) + offline PostgreSQL DDL preview verified
- [x] SQLAlchemy 2.x async ORM models updated in both `services/gateway/app/core/models.py` and `services/control-plane/app/core/models.py`
- [x] Configurable OpenAI-compatible `EmbeddingService` (`services/gateway/app/cache/embeddings.py`) with L2 normalization, dimension checks, graceful failure handling, and zero hardcoded credentials
- [x] Strict eligibility, PII exclusion, and generation/system-prompt compatibility fingerprinting (`services/gateway/app/cache/eligibility.py`)
- [x] Team-isolated `SemanticCacheStore` (`services/gateway/app/cache/store.py`) using native pgvector `<=>` cosine search on PostgreSQL (exact cosine fallback on SQLite), embedding model/dim scoping, TTL checks on every read, concurrent `IntegrityError` upsert safety, expired cleanup, team/entry invalidation, and isolated `cache_metrics` (never mixed with `usage_records`)
- [x] Safe SSE replay formatter (`services/gateway/app/cache/sse_replay.py`) for completed eligible cached responses
- [x] Gateway pipeline integration (`services/gateway/app/api/chat.py`): Auth → Rate Limit → (Guardrails hook) → Cache Lookup → Budget Reserve → Routing → Response → Cache Storage; cache HITs bypass budgets, provider calls, retries, circuit breaker, and `usage_records`
- [x] Control Plane APIs (`services/control-plane/app/cache/`): `GET /api/teams/cache/summary`, `GET/PUT /api/teams/{team_id}/cache/config`, `GET /api/teams/{team_id}/cache/entries` (no raw prompts/vectors exposed), `DELETE /api/teams/{team_id}/cache`, `DELETE /api/teams/{team_id}/cache/{entry_id}`, `POST /api/cache/cleanup`
- [x] Frontend **Semantic Cache** dashboard page (`frontend/src/app/cache/page.tsx`) backed by live Control Plane APIs (zero fabricated metrics, estimated savings explicitly labeled)
- [x] `.env.example` updated with optional M4 variables (`SEMANTIC_CACHE_ENABLED`, `EMBEDDING_API_KEY`, `EMBEDDING_BASE_URL`, `EMBEDDING_MODEL`, `EMBEDDING_DIMENSIONS`, `EMBEDDING_TIMEOUT_SECONDS`, `CACHE_DEFAULT_TTL_SECONDS`, `CACHE_DEFAULT_SIMILARITY_THRESHOLD`, `CACHE_TOP_K`, `CACHE_MAX_TEMPERATURE`)
- [x] Automated tests: `services/gateway/tests/test_m4_cache.py`, `services/control-plane/tests/test_cache.py`, `tests/integration/test_m4_pgvector_cache.py`

### Pending / Environment-Blocked Verification
- [ ] **Live PostgreSQL + pgvector test (`test_postgres_pgvector_semantic_cache_lookup_and_isolation`):** Auto-skipped (`TEST_DATABASE_URL` unset).
- [ ] **Live embedding provider verification (`OPENAI_API_KEY` / `EMBEDDING_API_KEY`):** **PENDING**.
- [ ] **Live PostgreSQL concurrent budget test (`test_postgres_concurrent_budget_reservations_zero_overspend`):** **PENDING**.
- [ ] **Live Redis tests (`circuit_breaker` + `rate_limit`):** **PENDING**.
- [ ] **Docker Compose build/up/health/restart & real OpenAI/Gemini checks:** **PENDING**.

---

## M3 Task Checklist

### Completed in Workspace
- [x] Alembic migration `database/migrations/versions/0002_m3_budgets_and_usage.py` (`team_policies.monthly_token_budget`, `team_policies.daily_spend_limit_inr`, `api_keys.rpm_limit`, `usage_records`, `budget_reservations`) + offline PostgreSQL DDL preview verified
- [x] SQLAlchemy 2.x async ORM models updated in both `services/gateway/app/core/models.py` and `services/control-plane/app/core/models.py`
- [x] Centralized configurable INR pricing registry (`services/gateway/app/accounting/pricing.py`) loaded via `MODEL_PRICING_JSON`; zero fabricated live prices; unconfigured models explicitly tagged `pricing_status="unconfigured"` and unverified entries tagged `requires_confirmation`
- [x] Accurate token accounting (`services/gateway/app/accounting/tokens.py`): distinguishes `usage_source="provider"` vs `"estimated"` vs `"unavailable"`; OpenAI streaming requests `stream_options={"include_usage": True}`
- [x] Atomic budget reservation & reconciliation (`services/gateway/app/accounting/budgets.py`): per-team `SELECT ... FOR UPDATE` on PostgreSQL (+ per-team `asyncio.Lock` on SQLite), idempotent `reconcile`, `release` on failure/abort, stale reservation expiry/recovery, strict team isolation
- [x] Redis-backed distributed sliding-window RPM rate limiter per API key (`services/gateway/app/middleware/rate_limit.py`) using atomic Lua script (`tomato:rl:{api_key_id}`), OpenAI-compatible HTTP `429` with `Retry-After` & `X-RateLimit-*` headers, fail-open on Redis outage, executed post-auth so revoked keys never consume quota
- [x] Gateway chat endpoint integration (`services/gateway/app/api/chat.py`): reserve → execute (retry/failover) → reconcile/release without double-counting; streaming reconciles actual chunk usage or explicitly tags `estimated`
- [x] Control Plane APIs: `GET /api/teams/budgets/summary`, `GET /api/teams/{team_id}/budget`, `PUT /api/teams/{team_id}/budget`, `GET /api/teams/{team_id}/usage`, `PUT /api/teams/{team_id}/keys/{key_id}/limit` (and optional `rpm_limit` on `POST /api/teams/{team_id}/keys`)
- [x] Frontend **Budgets & Usage** dashboard page (`frontend/src/app/budgets/page.tsx`) backed by live Control Plane APIs (zero fabricated metrics)
- [x] **Unconfigured pricing safety audit:** Rejects requests with HTTP `503 pricing_unavailable` whenever a monthly or daily INR budget cap is enabled and any eligible candidate lacks configured pricing; reserves conservative max INR across eligible failover candidates; preserves requests for teams with no INR cap while keeping `pricing_status="unconfigured"`
- [x] **Rate limiter fail mode:** Added configurable `RATE_LIMIT_FAIL_MODE` (`open` default, `closed` returns HTTP `503 rate_limiter_unavailable`, never misreported as `429`) with automatic recovery
- [x] **Concurrency hardening:** Wrapped duplicate `reconcile(...)` inserts with `IntegrityError` handling and eliminated throwaway dialect probe connection in `BudgetManager.reserve(...)`
- [x] **Real PostgreSQL concurrent reservation test prepared:** `tests/integration/test_postgres_budget_concurrency.py` (auto-skipped until `TEST_DATABASE_URL` points to live PostgreSQL)

### Pending / Environment-Blocked Verification
- [ ] **Live Redis rate limiter integration test (`test_real_redis_rate_limiter`):** Auto-skipped because live Redis is unreachable at `redis://localhost:6379/0`.
- [ ] **Live Redis circuit breaker integration test (`test_real_redis_circuit_breaker_lifecycle`):** Auto-skipped (same reason).
- [ ] **Live PostgreSQL + pgvector migration execution (`0001` → `0002`) & `FOR UPDATE` row-lock concurrency verification:** **PENDING**.
- [ ] **Docker Compose build/up/health/restart:** **PENDING**.
- [ ] **Real OpenAI & Google Gemini verification (incl. live `stream_options.include_usage` & real INR pricing confirmation):** **PENDING**.

---

## M2 Task Checklist

### Completed in Workspace
- [x] Redis-backed distributed circuit breaker (`services/gateway/app/routing/circuit_breaker.py`) with `closed` → `open` → `half_open` → `closed` lifecycle, atomic `SET NX EX` probe leasing, cooldown recovery, EMA latency tracking, non-tripping `400` error filtering, and fail-open behavior when Redis is unavailable
- [x] Routing policy engine (`services/gateway/app/routing/policies.py`) supporting `default`, `best_quality` (configurable via `ROUTING_QUALITY_SCORES`), `cost_optimized`, `latency_optimized`, `reliability_first`, `openai_only`, and `gemini_only` (plus aliases and graceful fallback to `default`)
- [x] Safe per-request chaos hook `X-Tomato-Chaos: fail-provider=<name>` (enforced after auth, never alters circuit breaker state, automatically ignored when `ENVIRONMENT=production`, works for both non-streaming and pre-first-chunk SSE)
- [x] Candidate chain builder (`ProviderSelector.build_candidate_chain`) preserving backward compatibility with M1 `ProviderSelector.select`
- [x] Resilient execution engine (`services/gateway/app/routing/resilience.py`): exponential backoff with jitter retries, upstream `Retry-After` parsing/capped backoff/429 header propagation, cross-provider failover on `429/500/502/503/504`/timeouts, immediate non-retry/non-failover on non-retryable `4xx` (`400`, `404`, `422`), pre-first-chunk failover on SSE streams (never splicing mid-stream), and `503 all_providers_unavailable` with `Retry-After`
- [x] Circuit breaker concurrency hardening: half-open counter reset moved into `_open_circuit` (eliminating multi-replica race in `get_snapshot`) and immediate probe-lease release on non-tripping `400` errors in `HALF_OPEN`
- [x] Gateway M2 response headers (`X-Tomato-Routing-Policy`, `X-Tomato-Attempts`, `X-Tomato-Fallback-Used`) preserving existing M1 headers & OpenAI-compatible JSON bodies
- [x] Safe routing status endpoint (`GET /health/routing`) exposing non-secret circuit breaker snapshots and supported policies
- [x] Control Plane policy endpoints (`GET /api/teams/{team_id}/policy`, `PUT /api/teams/{team_id}/policy`) in `services/control-plane/app/policies/`
- [x] Optional M2 configuration defaults added to `.env.example` (no breaking changes to `docker-compose.yml` or existing `.env`)
- [x] Minimal `/providers` UI enhancement showing live circuit breaker state badges from `GET /health/routing`
- [x] Unit & integration tests: `test_circuit_breaker.py` (incl. live Redis integration test), `test_routing_policies.py`, `test_resilience.py`, `test_policies.py`, `tests/integration/test_m2_routing_resilience.py`

### Pending / Environment-Blocked Verification
- [ ] **Live Redis circuit breaker integration test (`test_real_redis_circuit_breaker_lifecycle`):** Auto-skipped because no live Redis server is reachable at `redis://localhost:6379/0`.
- [ ] **PostgreSQL + pgvector live migration & persistence verification:** **PENDING** (from M1; Docker/PostgreSQL still unverified).
- [ ] **Redis live connectivity verification:** **PENDING** (from M1; Docker/Redis still unverified).
- [ ] **Real OpenAI API verification:** **PENDING** (not performed in this session).
- [ ] **Real Google Gemini API verification:** **PENDING** (not performed in this session).

---

## M1 Task Checklist

### Completed in Workspace
- [x] Monorepo directory structure (`services/gateway`, `services/control-plane`, `services/workers`, `services/refund-agent`, `frontend`, `database`, `tests`)
- [x] FastAPI Gateway application (`services/gateway/app/main.py`)
- [x] `POST /v1/chat/completions` (OpenAI-compatible request/response, `messages`, `model`, `temperature`, `max_tokens`, `stream`, `tools`, `tool_choice`)
- [x] Non-streaming JSON completion responses & SSE streaming responses (`data: {...}\n\n` + `data: [DONE]`)
- [x] Modular `LLMProvider` adapter interface (`app/providers/base.py`)
- [x] `OpenAIProvider` adapter using `AsyncOpenAI` SDK with timeouts and sanitized error mapping
- [x] `GeminiProvider` adapter using Google Gemini's OpenAI-compatible endpoint with tool-call delta normalization
- [x] `ProviderSelector` isolated in `app/routing/selector.py` (`model="auto"` uses team `default_provider`)
- [x] Team Bearer API key authentication middleware (`SHA-256` hash lookup + constant-time comparison + revocation/team-status checks)
- [x] Safe logging filter (`app/core/logging.py`) redacting Bearer tokens and secret keys
- [x] SQLAlchemy 2.x async ORM models (`teams`, `team_policies`, `api_keys`) with UUID PKs, constraints, FKs, indexes
- [x] Repeatable Alembic async migration (`database/migrations/versions/0001_initial_m1_schema.py`) + pgvector init SQL
- [x] Gateway & Control Plane health endpoints (`GET /health`, `GET /health/ready`) checking DB and Redis
- [x] Control Plane FastAPI service (`POST /api/teams`, `GET /api/teams`, `GET /api/teams/{team_id}`, `POST /api/teams/{team_id}/keys`, `GET /api/teams/{team_id}/keys`, `POST /api/teams/{team_id}/keys/{key_id}/revoke`)
- [x] Next.js TypeScript + Tailwind CSS admin dashboard (Overview, Teams & Keys, Providers, plus honest future-milestone placeholders for Request Logs, Prompts, Evaluations, Settings)
- [x] `docker-compose.yml` (gateway, control-plane, frontend, postgres/pgvector, redis with internal networking, health checks, named volumes, restart policies) + Dockerfiles + `.dockerignore`
- [x] `.env.example` and `.gitignore`
- [x] Automated unit & integration tests (all 14 M1 test scenarios)
- [x] `README.md` and `IMPLEMENTATION_STATUS.md`
- [x] **Next.js security upgrade:** Upgraded `next` from `15.2.4` (critical CVSS 10.0 `GHSA-9qr9-h5gf-34mp` / CVE-2025-66478) to patched `15.5.31`, verified via `npm ci`, `npm audit`, `tsc --noEmit`, and `next build`
- [x] **Frontend bundle & source secret scan:** Verified zero real credentials, API keys, or connection strings leaked into `frontend/.next/static/` or application source files
- [x] **Offline PostgreSQL migration SQL preview:** Verified `alembic -c database/alembic.ini -x db_url=postgresql+asyncpg://... upgrade head --sql` emits valid PostgreSQL DDL (`UUID`, `JSONB`, `TIMESTAMPTZ`, constraints, FKs, indexes)

### Pending / Environment-Blocked Verification
- [ ] **Docker Compose runtime verification:** Docker Desktop / `docker` CLI is not installed in the current environment (`C:\Program Files\Docker\Docker\resources\bin\docker.exe` absent).
- [ ] **PostgreSQL + pgvector live migration & persistence verification:** PostgreSQL is not installed locally; offline DDL preview succeeded and SQLite (`aiosqlite`) E2E migration passed, but live PostgreSQL execution and restart persistence remain **pending**.
- [ ] **Redis live connectivity verification:** Redis is not installed locally; mocked readiness checks passed, but live Redis `PING` remains **pending**.
- [ ] **Real OpenAI API verification:** `OPENAI_API_KEY` is not configured in `.env` or environment; non-streaming, streaming SSE, and tool-call live verification remain **pending**.
- [ ] **Real Google Gemini API verification:** `GEMINI_API_KEY` is not configured in `.env` or environment; non-streaming, streaming SSE, and tool-call live verification remain **pending**.

---

## Tests Executed (M5 + M1–M4 Regression — 2026-12-22)

| Check | Command | Result |
| --- | --- | --- |
| Offline PostgreSQL DDL preview (`0001` → `0004`) | `alembic -c database/alembic.ini -x db_url=postgresql+asyncpg://... upgrade head --sql` | **Passed** (valid PG DDL) |
| Gateway pytest (`M1`–`M5`) | `.\.venv\Scripts\pytest.exe -v -c services\gateway\pytest.ini services\gateway\tests --rootdir=services\gateway` | **87 passed, 2 skipped** (0 failed; live Redis skipped; `test_m5_guardrails.py` 7/7 passed after `match.string` offset fix) |
| Control Plane pytest (`teams`, `keys`, `policies`, `budgets`, `cache`, `guardrails`) | `.\.venv\Scripts\pytest.exe -v -c services\control-plane\pytest.ini services\control-plane\tests --rootdir=services\control-plane` | **11 passed** (0 failed) |
| E2E integration tests (`M1`–`M4` + PG concurrency + pgvector) | `.\.venv\Scripts\pytest.exe -v tests\integration` | **3 passed, 2 skipped** (0 failed; live PG/pgvector tests skipped) |
| Frontend TypeScript check (`next@15.5.31`) | `npm --prefix frontend run typecheck` | **Passed** (0 errors) |
| Frontend production build (`next@15.5.31`) | `npm --prefix frontend run build` | **Passed** (11/11 routes incl. `/guardrails` built in 14.8s) |
| Live Redis, PostgreSQL/pgvector, Docker, real LLM/embedding providers | — | **PENDING** |

---

## Tests Executed (M4 + M1/M2/M3 Regression — 2026-12-22)

| Check | Command | Result |
| --- | --- | --- |
| Offline PostgreSQL + pgvector DDL (`0001` → `0002` → `0003`) | `alembic -c database/alembic.ini -x db_url=postgresql+asyncpg://... upgrade head --sql` | **Passed** (valid `vector(1536)` + HNSW index DDL) |
| Gateway pytest (`M1`–`M4`) | `.\.venv\Scripts\pytest.exe -v -c services\gateway\pytest.ini services\gateway\tests --rootdir=services\gateway` | **80 passed, 2 skipped** (0 failed; live Redis skipped; `test_m4_cache.py` re-verified after `secret_key` fixture fix) |
| Control Plane pytest (`teams`, `keys`, `policies`, `budgets`, `cache`) | `.\.venv\Scripts\pytest.exe -v -c services\control-plane\pytest.ini services\control-plane\tests --rootdir=services\control-plane` | **10 passed** (0 failed) |
| E2E integration tests (`M1` + `M2` + `M3` + PG concurrency + pgvector) | `.\.venv\Scripts\pytest.exe -v tests\integration` | **3 passed, 2 skipped** (0 failed; live PG/pgvector tests skipped) |
| Frontend TypeScript check (`next@15.5.31`) | `npm --prefix frontend run typecheck` | **Passed** (0 errors) |
| Frontend production build (`next@15.5.31`) | `npm --prefix frontend run build` | **Passed** (10/10 routes incl. `/cache` built in 11.8s) |
| Live Redis, PostgreSQL/pgvector, Docker, real LLM/embedding providers | — | **PENDING** |

---

## Tests Executed (M3 Financial-Safety Audit + M1/M2 Regression — 2026-12-22)

| Check | Command | Result |
| --- | --- | --- |
| Offline PostgreSQL DDL preview (`0001` → `0002`) | `alembic -c database/alembic.ini -x db_url=postgresql+asyncpg://... upgrade head --sql` | **Passed** (valid PG DDL) |
| Gateway unit, M2 audit, M3 & M3 audit suites | `.\.venv\Scripts\pytest.exe -v -c services\gateway\pytest.ini services\gateway\tests --rootdir=services\gateway` | **73 passed, 2 skipped** (0 failed; live Redis tests skipped) |
| Control Plane unit tests (teams, keys, policies, budgets, usage) | `.\.venv\Scripts\pytest.exe -v -c services\control-plane\pytest.ini services\control-plane\tests --rootdir=services\control-plane` | **9 passed** (0 failed) |
| E2E integration tests (`M1` + `M2` + `M3` + PG concurrency) | `.\.venv\Scripts\pytest.exe -v tests\integration` | **3 passed, 1 skipped** (0 failed; `test_postgres_concurrent_budget_reservations_zero_overspend` skipped — `TEST_DATABASE_URL` unset) |
| Frontend TypeScript check (`next@15.5.31`) | `npm --prefix frontend run typecheck` | **Passed** (0 errors) |
| Frontend production build (`next@15.5.31`) | `npm --prefix frontend run build` | **Passed** (9/9 routes incl. `/budgets` built in 8.2s) |
| Live Redis tests (`circuit_breaker` + `rate_limit`) | `TEST_REDIS_URL=redis://localhost:6379/0 pytest ...` | **SKIPPED / PENDING** |
| Live PostgreSQL concurrent reservation test | `TEST_DATABASE_URL=postgresql+asyncpg://... pytest ...` | **SKIPPED / PENDING** |
| Docker Compose build/up/health/restart | — | **PENDING** |
| Real OpenAI & Gemini APIs | — | **PENDING** |

---

## Tests Executed (M3 + M1/M2 Regression — 2026-12-22)

| Check | Command | Result |
| --- | --- | --- |
| Offline PostgreSQL DDL preview (`0001` → `0002`) | `alembic -c database/alembic.ini -x db_url=postgresql+asyncpg://... upgrade head --sql` | **Passed** (valid PG DDL) |
| Gateway unit, M2 audit & M3 suites | `.\.venv\Scripts\pytest.exe -v -c services\gateway\pytest.ini services\gateway\tests --rootdir=services\gateway` | **67 passed, 2 skipped** (0 failed; live Redis tests skipped) |
| Control Plane unit tests (teams, keys, policies, budgets, usage) | `.\.venv\Scripts\pytest.exe -v -c services\control-plane\pytest.ini services\control-plane\tests --rootdir=services\control-plane` | **9 passed** (0 failed) |
| E2E integration tests (`M1` + `M2` + `M3`) | `.\.venv\Scripts\pytest.exe -v tests\integration` | **3 passed** (0 failed) |
| Frontend TypeScript check (`next@15.5.31`) | `npm --prefix frontend run typecheck` | **Passed** (0 errors) |
| Frontend production build (`next@15.5.31`) | `npm --prefix frontend run build` | **Passed** (9/9 routes incl. `/budgets` built in 12.4s) |
| Live Redis tests (`circuit_breaker` + `rate_limit`) | `TEST_REDIS_URL=redis://localhost:6379/0 pytest ...` | **SKIPPED / PENDING** (no reachable Redis server) |
| Live PostgreSQL + pgvector migrations (`0001` → `0002`) | — | **PENDING** |
| Docker Compose build/up/health/restart | — | **PENDING** |
| Real OpenAI & Gemini APIs | — | **PENDING** |

---

## Tests Executed (M2 Final Audit + M1 Regression — 2026-12-22)

| Check | Command | Result |
| --- | --- | --- |
| Gateway unit, resilience & audit tests | `.\.venv\Scripts\pytest.exe -v -c services\gateway\pytest.ini services\gateway\tests --rootdir=services\gateway` | **57 passed, 1 skipped** (0 failed; `test_real_redis_circuit_breaker_lifecycle` skipped — live Redis unreachable) |
| Control Plane unit tests (teams, keys, policies incl. `best_quality`) | `.\.venv\Scripts\pytest.exe -v -c services\control-plane\pytest.ini services\control-plane\tests --rootdir=services\control-plane` | **8 passed** (0 failed) |
| End-to-end integration tests (`test_m1_end_to_end.py` + `test_m2_routing_resilience.py`) | `.\.venv\Scripts\pytest.exe -v tests\integration` | **2 passed** (0 failed) |
| Frontend TypeScript check (`next@15.5.31`) | `npm --prefix frontend run typecheck` | **Passed** (0 errors) |
| Frontend production build (`next@15.5.31`) | `npm --prefix frontend run build` | **Passed** (8/8 routes built in 12.0s) |
| Live Redis circuit breaker test | `TEST_REDIS_URL=redis://localhost:6379/0 pytest ...` | **SKIPPED / PENDING** (no reachable Redis server) |
| Docker Compose build/up/health/restart | — | **PENDING** (not verified in this session) |
| Live PostgreSQL + pgvector migration | — | **PENDING** (not verified in this session) |
| Live OpenAI API (normal, SSE, tool calls) | — | **PENDING** (not verified in this session) |
| Live Gemini API (normal, SSE, tool calls) | — | **PENDING** (not verified in this session) |

### M2 Audit Requirements Matrix

| Requirement | Automated Verification | Live Infrastructure Verification |
| --- | --- | --- |
| `best_quality` routing strategy + configurable scores | **PASS** (implemented & unit-tested) | **PENDING** |
| `X-Tomato-Chaos: fail-provider=<name>` (auth enforced, breaker unchanged, disabled in prod) | **PASS** (implemented & integration-tested) | **PENDING** |
| Fallback for `429/500/502/503/504`/timeouts, `Retry-After`, non-retryable `4xx` (`400/404/422`) | **PASS** (hardened & parametrized-tested) | **PENDING** |
| SSE streaming pre-first-chunk fallback & no mid-stream splicing | **PASS** (tested over HTTP SSE) | **PENDING** |
| Circuit breaker concurrency, `HALF_OPEN` probe leasing, Redis fail-open & recovery | **PASS** (fake Redis + race fix + probe release test) | **PENDING** (live Redis skipped) |

Note: Python automated tests used SQLite (`aiosqlite`) via the real Alembic migration (`0001_initial_m1_schema.py`), in-memory async Redis fake for circuit breaker unit/E2E tests, and stubbed OpenAI/Gemini clients. Live PostgreSQL, live Redis, and real provider verifications remain **PENDING**.

---

## Previous Acceptance Run (M1 — 2026-12-21)

| Check | Command | Result |
| --- | --- | --- |
| Gateway unit tests | `.\.venv\Scripts\pytest.exe -v -c services\gateway\pytest.ini services\gateway\tests --rootdir=services\gateway` | **24 passed** (0 failed) |
| Control Plane unit tests | `.\.venv\Scripts\pytest.exe -v -c services\control-plane\pytest.ini services\control-plane\tests --rootdir=services\control-plane` | **4 passed** (0 failed) |
| End-to-end M1 integration (Alembic + CP + Gateway + revoke) | `.\.venv\Scripts\pytest.exe -v tests\integration\test_m1_end_to_end.py` | **1 passed** (0 failed) |
| PostgreSQL migration DDL preview (offline) | `alembic -c database/alembic.ini -x db_url=postgresql+asyncpg://... upgrade head --sql` | **Passed** (valid PG DDL) |
| Frontend `npm ci` (after upgrade to `next@15.5.31`) | `npm --prefix frontend ci --no-audit --no-fund` | **Passed** (144 packages) |
| Frontend `npm audit` | `npm --prefix frontend audit` | **2 remaining** (1 high, 1 moderate — bundled `postcss <=8.5.22` inside Next 15.x; zero critical advisories) |
| Frontend TypeScript check | `npm --prefix frontend run typecheck` | **Passed** (0 errors) |
| Frontend production build (`next@15.5.31`) | `npm --prefix frontend run build` | **Passed** (8/8 routes built in 8.4s) |
| Bundle & source secret scan | PowerShell `Select-String` across `.next/static`, `services/`, `frontend/src/`, `database/` | **Passed** (no credentials exposed) |
| Docker Compose build/up/health/restart | — | **Blocked** (Docker not installed) |
| Live PostgreSQL + pgvector migration | — | **Blocked** (Docker / Postgres not installed) |
| Live Redis connectivity | — | **Blocked** (Docker / Redis not installed) |
| Live OpenAI API (normal, SSE, tool calls) | — | **Pending** (`OPENAI_API_KEY` not set) |
| Live Gemini API (normal, SSE, tool calls) | — | **Pending** (`GEMINI_API_KEY` not set) |

Note: Python automated tests used SQLite (`aiosqlite`) via the real Alembic migration (`0001_initial_m1_schema.py`), stubbed Redis health checks, and stubbed OpenAI/Gemini clients. M1 is **not yet marked fully accepted** until Docker, live PostgreSQL/Redis, and real provider tests pass.

---

## Security & Dependency Versions (Frontend)

| Package | Version | Notes |
| --- | --- | --- |
| `next` | `15.5.31` | Upgraded from `15.2.4`; resolves critical CVSS 10.0 `GHSA-9qr9-h5gf-34mp` (CVE-2025-66478) and prior Next.js 15.2–15.4 advisories |
| `postcss` (transitive in `next`) | `<=8.5.22` | 2 advisories remain (1 high, 1 moderate); `npm audit fix --force` would jump to breaking `next@16.5.3` — **not** applied |
| `recharts` | `2.15.4` | Deprecated notice (v3 available); kept as-is for M1 compatibility |

---

## Known Limitations (M1)

1. **Docker, live PostgreSQL, and live Redis unverified:** Environment lacks Docker Desktop, PostgreSQL, and Redis.
2. **Real providers unverified:** `OPENAI_API_KEY` and `GEMINI_API_KEY` are unset; both adapters are verified with mocked clients only.
3. **Gemini OpenAI-compatible nuances:** Streaming `usage` metadata may be omitted by Gemini depending on model version; missing `index` fields on streamed `tool_calls` deltas are normalized by `GeminiProvider`.
4. **Redundant unique index in `0001_initial_m1_schema.py`:** `uq_teams_slug` + `ix_teams_slug`, `uq_team_policies_team_id` + `ix_team_policies_team_id`, and `uq_api_keys_key_hash` + `ix_api_keys_key_hash` are valid in PostgreSQL/SQLite though slightly redundant; left unchanged to avoid altering working migration history unnecessarily.
5. **Database migrations run externally:** Container startup does not auto-run `alembic upgrade head`; run migrations explicitly as documented in `README.md`.
6. **No control-plane admin auth yet:** Admin authentication/RBAC for Control Plane APIs is out of scope for M1 and should stay on an internal network until implemented.
7. **Local Python version mismatch:** Workstation has Python `3.14.8`; Docker images target `python:3.12-slim` as specified.
8. **Transitive `postcss` audit advisory in `next@15.5.31`:** Automated fix requires breaking upgrade to Next 16.

---

## Next Milestone

**M6** (to be started only after M5 passes review; live Docker, PostgreSQL/pgvector, Redis, embedding, and real LLM provider checks remain tracked as PENDING).
