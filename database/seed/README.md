# Database Seed Data (M8)

Sample seed data for the **Refund Resolution Reference Agent (M8)** lives in
`services/refund-agent/app/seed.py`. All customers, emails, phone numbers, and
orders are strictly fictional.

Run manually after Alembic migrations (`0001` → `0007`):

```bash
cd services/refund-agent
DATABASE_URL="postgresql+asyncpg://tomato:<pw>@localhost:5432/tomato_ai" python -m app.seed
```

Seeding is idempotent and also runs automatically on `refund-agent` startup when
`REFUND_AGENT_SEED_ON_STARTUP=true`.
