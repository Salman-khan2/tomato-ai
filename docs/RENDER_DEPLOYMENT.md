# Deploying Tomato AI Platform on Render

This guide walks through deploying the Tomato AI Platform using the root-level [`render.yaml`](../render.yaml) Blueprint.

> **Important:** Preparing `render.yaml` does **not** deploy or create any Render resources. You control when and which services are created, and whether paid instances are enabled.

---

## Architecture Overview

| Render Service | Type | Dockerfile / Context | Default Port | Plan in `render.yaml` |
|---|---|---|---|---|
| `tomato-postgres` | Render PostgreSQL 16 | Managed (`pgvector` supported) | `5432` (private) | `free` (expires in 30 days) |
| `tomato-redis` | Render Key Value | Managed (Redis-compatible, `noeviction`) | `6379` (private) | `free` (~25 MB RAM) |
| `tomato-gateway` | Web Service (Docker) | `services/gateway/Dockerfile` | `8000` | `free` |
| `tomato-control-plane` | Web Service (Docker) | `services/control-plane/Dockerfile` | `8001` | `free` |
| `tomato-refund-agent` | Web Service (Docker) | `services/refund-agent/Dockerfile` | `8002` | `free` |
| `tomato-frontend` | Web Service (Docker) | `frontend/Dockerfile` | `3000` | `free` |
| `tomato-trace-worker` | Background Worker (Docker) | `services/workers/trace_worker/Dockerfile` | n/a | **Disabled (commented out)** — requires `starter` (~$7/mo) |

All active resources are placed in `region: oregon` on `plan: free` ($0/mo base cost). `tomato-postgres` and `tomato-redis` stay private (`ipAllowList: []`); web-to-web calls (`GATEWAY_URL`, `NEXT_PUBLIC_*`, `CORS_ORIGINS`) use public `https://*.onrender.com` URLs instead of relying on free-service-to-free-service private networking.

> **Notice on `$PORT`:** `render.yaml` does **not** hardcode `PORT`. Each backend Dockerfile binds `0.0.0.0:${PORT:-<default>}` and Next.js standalone binds `0.0.0.0` using Render's injected runtime `PORT` automatically.
>
> **Notice on `DATABASE_URL`:** Render PostgreSQL supplies `postgresql://...` (and external URLs may include `?sslmode=require`). All four Python services and `database/migrations/env.py` automatically normalize `postgres://` / `postgresql://` → `postgresql+asyncpg://` and `sslmode=` → `ssl=` for `asyncpg`.

---

## 1. Render Account Setup

1. Create or sign in to an account at [render.com](https://render.com).
2. Confirm you are on the **Hobby (Free)** workspace plan for minimal cost.
3. Do **not** add a payment method if you only want the **$0/mo simplified demo** (comment out `tomato-trace-worker` before applying the Blueprint — see Section 10).

---

## 2. Connect Your GitHub Repository

1. In the Render Dashboard, click **New + → Blueprint**.
2. Connect your GitHub account (or paste your public repository URL).
3. Select the Tomato AI repository and the branch containing `render.yaml`.

---

## 3. Blueprint Deployment

1. Review the resources parsed from `render.yaml`.
2. **Choose your mode:**
   - **$0/mo Initial Deployment (current `render.yaml` default):** 6 active `plan: free` resources (`tomato-postgres`, `tomato-redis`, `tomato-gateway`, `tomato-control-plane`, `tomato-refund-agent`, `tomato-frontend`). `tomato-trace-worker` is commented out. Gateway stays healthy because `TRACE_REDIS_MODE=best_effort` prevents trace enqueue failures from blocking completions. *(Note: M7 Observability dashboard charts will remain empty until a worker drains `tomato:traces` into PostgreSQL.)*
   - **Full 7-component deployment (optional paid upgrade):** uncomment the `tomato-trace-worker` block (`plan: starter`, ~$7/mo) before clicking **Apply**.
3. Enter the `sync: false` environment variables prompted during Blueprint setup (or fill them right after creation — see Section 4).
4. Click **Apply**.

---

## 4. Environment Variable Configuration

### Auto-Wired by `render.yaml` (no manual action)
- `DATABASE_URL` (internal Render PostgreSQL connection string)
- `REDIS_URL` (internal Render Key Value connection string)
- `SECRET_KEY` (auto-generated random value via `generateValue: true`)
- Model defaults (`OPENAI_MODEL=gpt-5.4-mini`, `GEMINI_MODEL=gemini-3.5-flash-lite`), `ROUTING_QUALITY_SCORES`, `MODEL_PRICING_JSON`, `TRACE_*`, `RATE_LIMIT_*`, `BUDGET_ENFORCEMENT_ENABLED=true`, `SEMANTIC_CACHE_ENABLED=true`, `PORT`.

### Manual Variables (`sync: false`)

| Service | Variable | Value to Enter |
|---|---|---|
| `tomato-gateway` | `OPENAI_API_KEY` | Your OpenAI API key *(never commit to Git)* |
| `tomato-gateway` | `GEMINI_API_KEY` | Your Google AI Studio / Gemini API key |
| `tomato-gateway` | `EMBEDDING_API_KEY` | Optional — defaults to `OPENAI_API_KEY` if left blank |
| `tomato-gateway` | `CORS_ORIGINS` | `https://<tomato-frontend>.onrender.com` |
| `tomato-control-plane` | `GATEWAY_URL` | `https://<tomato-gateway>.onrender.com` *(public HTTPS URL; no trailing slash)* |
| `tomato-control-plane` | `CORS_ORIGINS` | `https://<tomato-frontend>.onrender.com` |
| `tomato-control-plane` | `EVAL_GATEWAY_API_KEY` | Optional — default team key for background evals |
| `tomato-control-plane` | `OPENAI_API_KEY` / `GEMINI_API_KEY` | Optional — used only for configured status flags |
| `tomato-refund-agent` | `GATEWAY_URL` | `https://<tomato-gateway>.onrender.com` *(public HTTPS URL; no trailing slash)* |
| `tomato-refund-agent` | `REFUND_AGENT_API_KEY` | Dedicated team API key created via Control Plane (**never** put OpenAI/Gemini keys here) |
| `tomato-refund-agent` | `REFUND_AGENT_SERVICE_TOKEN` | Strong random secret (**mandatory** when `ENVIRONMENT=production`; otherwise endpoints return `503`) |
| `tomato-refund-agent` | `CORS_ORIGINS` | `https://<tomato-frontend>.onrender.com` |
| `tomato-frontend` | `FRONTEND_API_URL` | `https://<tomato-control-plane>.onrender.com` |
| `tomato-frontend` | `NEXT_PUBLIC_CONTROL_PLANE_URL` | `https://<tomato-control-plane>.onrender.com` |
| `tomato-frontend` | `NEXT_PUBLIC_GATEWAY_URL` | `https://<tomato-gateway>.onrender.com` |
| `tomato-frontend` | `REFUND_AGENT_URL` | **Server-only** — `https://<tomato-refund-agent>.onrender.com` *(used by `/api/refund-agent/[...path]` proxy)* |
| `tomato-frontend` | `REFUND_AGENT_SERVICE_TOKEN` | **Server-only secret** — exact same token set on `tomato-refund-agent` *(never prefixed with `NEXT_PUBLIC_`)* |
| `tomato-frontend` | `DEMO_ACCESS_CODE` | **Server-only secret** — passcode required to unlock `/refund-agent` and obtain an `HttpOnly` session cookie |
| `tomato-frontend` | `DEMO_SESSION_SECRET` | **Auto-generated** (`generateValue: true`) — server-only HMAC-SHA256 signing key for demo session cookies |

> **Security:** Keep `TOMATO_EVAL_MODE=false` and `CHAOS_HOOK_ENABLED=false` in public deployments unless intentionally running an evaluation harness. Never put provider API keys, `REFUND_AGENT_SERVICE_TOKEN`, `DEMO_ACCESS_CODE`, or `DEMO_SESSION_SECRET` in any `NEXT_PUBLIC_*` variable.

> **Refund Agent Browser Proxy:** The `/refund-agent` UI never calls `tomato-refund-agent` directly from the browser. All six endpoints go through same-origin `/api/refund-agent/...`, which enforces: (1) a valid `HttpOnly` HMAC-signed demo session cookie obtained via `POST /api/demo-auth/login`, (2) per-client sliding-window rate limits (`30`/min general, `10`/min `/chat`), (3) strict method/path/body/identifier validation, and (4) server-only `X-Service-Token` injection toward `REFUND_AGENT_URL`. *(Note: Control Plane APIs remain directly browser-accessible for the admin console; add full user auth before exposing sensitive production teams.)*

---

## 5. Database Migrations (Run Once — Do Not Run from Every Replica)

Render Blueprints do not have Docker Compose's one-shot `migrate` container dependency, and `preDeployCommand` is only available on **paid** plans. Run Alembic migrations (`0001` → `0007`) **once** after `tomato-postgres` is provisioned:

### Option A — From your local machine against Render External Database URL
1. In Render Dashboard → `tomato-postgres` → **Access Control / IP Allow List**, temporarily add your current public IPv4 address (do **not** leave `0.0.0.0/0` enabled!).
2. Copy the **External Database URL** from Render (do not commit it).
3. Run from the repository root (PowerShell):
   ```powershell
   $env:DATABASE_URL = "<RENDER_EXTERNAL_DATABASE_URL>"
   python -m alembic -c database/alembic.ini upgrade head
   python -m alembic -c database/alembic.ini current
   Remove-Item Env:DATABASE_URL
   ```
   Expected head revision: `0007_m8_refund_agent`.
   Migration `0003_m4_semantic_cache.py` runs `CREATE EXTENSION IF NOT EXISTS vector` automatically on PostgreSQL (supported on Render Postgres).
4. **Immediately remove your IP** from `tomato-postgres` **IP Allow List** so the database returns to internal-only access.

### Option B — If upgrading to a paid service later
Create a one-off Render job/cron or build `database/Dockerfile.migrate` as a manual migration command pointing at the internal `DATABASE_URL`.

---

## 6. Recommended Deployment / Setup Order

1. `tomato-postgres` and `tomato-redis` become **Available**.
2. Run **one-time Alembic migrations** (Section 5).
3. `tomato-gateway` and `tomato-control-plane` come online (check `/health/ready`).
4. Create your first team and API key via Control Plane (`POST /api/teams`), and create a dedicated team API key for the Refund Agent (`REFUND_AGENT_API_KEY`).
5. Set `REFUND_AGENT_API_KEY`, `REFUND_AGENT_SERVICE_TOKEN`, and `GATEWAY_URL` on `tomato-refund-agent`, then redeploy it.
6. Set `CORS_ORIGINS` on backend services using the exact `https://<tomato-frontend>.onrender.com` origin.
7. Set all `NEXT_PUBLIC_*` URLs on `tomato-frontend`, then trigger **Manual Deploy → Clear build cache & deploy** so Next.js bakes the real Render URLs into its static client bundle.
8. *(Paid full mode only)* `tomato-trace-worker` starts consuming `tomato:traces` automatically using the shared `tomato-redis` and `tomato-postgres`.

---

## 7. Health-Check Verification

After migrations finish, verify both liveness (`/health`) and schema-aware readiness (`/health/ready`):

```powershell
# Gateway
Invoke-RestMethod https://<tomato-gateway>.onrender.com/health
Invoke-RestMethod https://<tomato-gateway>.onrender.com/health/ready

# Control Plane
Invoke-RestMethod https://<tomato-control-plane>.onrender.com/health
Invoke-RestMethod https://<tomato-control-plane>.onrender.com/health/ready

# Refund Agent
Invoke-RestMethod https://<tomato-refund-agent>.onrender.com/health
Invoke-RestMethod https://<tomato-refund-agent>.onrender.com/health/ready

# Swagger UI
Start-Process "https://<tomato-gateway>.onrender.com/docs"
```

Expected:
- `/health/ready` returns HTTP `200` with `"database": { "status": "ok" }` (and `"redis": { "status": "ok" }` on Gateway and Control Plane).
- Gateway `/health` reports `openai.default_model: "gpt-5.4-mini"` and `gemini.default_model: "gemini-3.5-flash-lite"`.

---

## 8. Public URL Configuration

- Public URLs are only needed on:
  - `tomato-frontend` (browser dashboard)
  - `tomato-gateway` (OpenAI-compatible API + Swagger `/docs`)
  - `tomato-control-plane` (called directly by browser dashboard)
  - `tomato-refund-agent` (called directly by browser `/refund-agent` page)
- **Never expose** `tomato-postgres` or `tomato-redis` publicly — `ipAllowList: []` is set on both in `render.yaml`.
- Because Next.js embeds `NEXT_PUBLIC_*` variables at **Docker build time**, any change to those URLs requires rebuilding `tomato-frontend`.

---

## 9. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `/health/ready` returns `503 schema_not_migrated` | One-time Alembic migrations have not been run | Run Section 5 (`alembic upgrade head`) |
| `InvalidRequestError: asyncio extension requires an async driver` | Raw `postgresql://` URL bypassed normalization | Ensure latest code with `_normalize_database_url` is deployed |
| `pgvector` extension error during `0003` | Postgres version/extension unavailable | Confirm Render Postgres 16 is provisioned (`CREATE EXTENSION IF NOT EXISTS vector;`) |
| Frontend still calls `http://localhost:8001` | `NEXT_PUBLIC_*` vars were set after build | Set them in Render Dashboard and run **Manual Deploy → Clear build cache & deploy** on `tomato-frontend` |
| Browser CORS errors | `CORS_ORIGINS` missing or trailing slash mismatch | Set exact `https://<tomato-frontend>.onrender.com` (no trailing slash) |
| Refund Agent returns `503` on `/api/*` | `REFUND_AGENT_SERVICE_TOKEN` unset with `ENVIRONMENT=production` | Set `REFUND_AGENT_SERVICE_TOKEN` on `tomato-refund-agent` |
| Gateway returns `503 pricing_unavailable` | `OPENAI_MODEL` / `GEMINI_MODEL` overridden without matching `MODEL_PRICING_JSON` | Keep `render.yaml` defaults aligned (`gpt-5.4-mini`, `gemini-3.5-flash-lite`) |
| Slow first request (~50–60s) | Free Web Service woke from 15-min inactivity sleep | Expected on Free tier; hit `/health` to warm up before a live demo |
| Observability traces empty | `tomato-trace-worker` omitted on Free tier | Expected in $0/mo mode; upgrade to `tomato-trace-worker` (`starter`) for persistent trace ingestion |
| Redis OOM errors | Free Key Value hit ~25 MB limit | Lower `TRACE_STREAM_MAXLEN` (e.g. `5000`) or upgrade Key Value |

---

## 10. Expected Costs & Free-Tier Limitations

### Pricing Breakdown (Approximate Render Pricing — Verify Current Rates on render.com/pricing)

| Mode | Services Included | Estimated Monthly Cost | Key Limitations |
|---|---|---|---|
| **Simplified Hackathon Demo** | `postgres` (free), `redis` (free), `gateway` (free), `control-plane` (free), `refund-agent` (free), `frontend` (free) | **$0 / mo** *(plus LLM API usage)* | Web services sleep after 15 min idle (~50s cold start); 750 shared free instance-hours/mo across the workspace; Postgres **deleted after 30 days** (1 GB max); Key Value ~25 MB ephemeral; no background Trace Worker (Observability stays empty) |
| **Full 7-Service Architecture** | All 6 above + `tomato-trace-worker` (`starter`) | **~$7 / mo** *(minimum paid worker)* | Same Free limits on Postgres/Redis/Web services until upgraded |
| **Always-On Demo (recommended for judging day)** | Upgrade 4 web services + worker + Postgres + Key Value to `starter` / basic | **~$45–55 / mo** | No cold starts, persistent Postgres, full async tracing, automated `preDeployCommand` possible |

### Free-Tier Caveats to Plan Around
- **750 free instance-hours/month** are shared across your workspace. Running 4 free web services continuously only stays within 750 hours if idle services sleep as designed.
- **Render Free PostgreSQL expires after 30 days.** Back up data or upgrade before day 30 if keeping the deployment long-term.
- **No free Background Worker.** Render requires a paid plan (`starter` or higher) for `type: worker`.
- **No public DB/Redis:** Keep `ipAllowList: []` except during one-time migrations.
- **Core Gateway Only ($0/mo minimal option):** If you want maximum free-tier uptime hours for a pure API demo, deploy only `tomato-postgres`, `tomato-redis`, `tomato-gateway`, and `tomato-control-plane` (plus `tomato-frontend` if needed).
