# Trace Worker (M7)

Standalone asynchronous trace ingestion worker for the Tomato AI Platform.

## Pipeline
`Gateway → Redis Stream (tomato:traces) → Trace Worker (consumer group) → PostgreSQL (request_traces) → Control Plane Observability API → Dashboard`

## Guarantees
- **Idempotency:** Unique `request_id` constraint prevents duplicate trace rows on retries.
- **Crash recovery:** On startup and every 15s, `XAUTOCLAIM` reclaims pending unacknowledged messages from stopped/crashed workers.
- **Bounded retries & DLQ:** Failures increment `tomato:traces:retries` per message ID; after `TRACE_MAX_RETRIES` (default `3`), the event moves to `tomato:traces:dlq` and is acknowledged so it never blocks the queue.
- **Retention:** Deletes rows older than `TRACE_RETENTION_DAYS` (default `30`) periodically.
- **Privacy:** Logs only message IDs, attempt counts, and exception class names — never raw prompts, responses, PII, or API keys.
- **Graceful shutdown:** Handles `SIGTERM`/`SIGINT` cleanly and publishes final stats to `tomato:traces:worker_stats`.

## Environment Variables
- `DATABASE_URL`, `REDIS_URL`
- `TRACE_STREAM_KEY` (default `tomato:traces`)
- `TRACE_DLQ_KEY` (default `tomato:traces:dlq`)
- `TRACE_CONSUMER_GROUP` (default `tomato-trace-workers`)
- `TRACE_BATCH_SIZE` (default `50`)
- `TRACE_MAX_RETRIES` (default `3`)
- `TRACE_CLAIM_IDLE_MS` (default `30000`)
- `TRACE_RETENTION_DAYS` (default `30`)
