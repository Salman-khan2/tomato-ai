# Refund Resolution Reference Agent (M8)

A standalone FastAPI service demonstrating how a product team uses **Tomato AI Gateway**
for an AI-powered refund-resolution workflow.

> **Disclaimer:** All refund operations in this service are **simulated** (`is_simulated=true`).
> No real payment gateway transaction is executed, and no money is transferred to any bank
> account or payment method.

## Architecture
`User → Next.js (/refund-agent) → Refund Agent (:8002) → Allowlisted Tools → Tomato AI Gateway (:8000) → LLM Provider`

- **Gateway-only:** Never imports OpenAI/Gemini SDKs and never receives provider API keys.
- **Dedicated team:** Uses its own team API key (`REFUND_AGENT_API_KEY`).
- **Inherited controls:** Every LLM call automatically passes through M1 Auth, M2 Routing/Failover,
  M3 Budgets/RPM limits, M5 Guardrails, M6 Prompt Registry, and M7 Observability tracing.

## Prompt Registry Integration (M6)
1. Register a prompt named `refund-resolution-agent` under the Refund Agent team using
   `REFUND_AGENT_PROMPT_TEMPLATE` from `app/prompt_template.py`.
2. Promote version `v1`.
3. Every chat turn resolves the promoted version via Gateway `prompt: {"name": "refund-resolution-agent", "variables": {"customer_id": "...", "refund_window_days": "30"}}`.
4. Edit/evaluate/promote/roll back versions in `/prompts` without restarting `refund-agent`.

## Tools (Strict Allowlist)
1. `get_order_details` — enforces customer ownership.
2. `check_refund_eligibility` — runs deterministic `app/policy.py` rules.
3. `get_customer_orders` — lists the customer's orders and refund statuses.
4. `create_refund_request` — requires explicit confirmation **and** re-validates all rules inside a locked transaction.
5. `get_refund_status` — enforces customer ownership.

## Demo Guide
1. Open `/refund-agent` and select a sample fictional customer (e.g., `CUST-101 Aarav Mehta`).
2. Inspect orders (`ORD-1001` eligible, `ORD-1002` expired, `ORD-1003` partially refunded).
3. Ask the assistant about an order or refund in chat.
4. Review the deterministic eligibility decision and remaining refundable amount.
5. Use the explicit **Confirmation** card to submit a simulated pending refund request.
6. Click **Simulate Processed** or **Simulate Failed** to test audit-logged state transitions.
7. Open `/observability` (filtering by the Refund Agent team) to inspect traces, tool turns, tokens, latency, and prompt version.

## Evaluation Scenarios
`app/eval_dataset.py` defines 12 deterministic scenarios (eligible, not found, wrong owner, failed payment, expired window, fully refunded, partial refund, excess amount, duplicate pending refund, refund status, order status, and prompt-injection policy override).
