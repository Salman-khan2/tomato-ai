# Evaluation Runner (M6)

In Milestone 6, background evaluation execution lives inside the Control Plane service
(`services/control-plane/app/evaluations/runner.py`) using FastAPI/asyncio background tasks
and PostgreSQL persistence (`eval_runs`, `eval_combination_results`, `eval_case_results`).

Every evaluation call is routed through the real Gateway `POST /v1/chat/completions`
endpoint with `X-Tomato-No-Cache: true` so authentication, M3 budgets/rate limits,
M2 routing policies, and M5 guardrails are always enforced.

This standalone worker directory is reserved if evaluations are later split into a
dedicated horizontally scaled worker process.
