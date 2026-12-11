# Production Notes

What I'd change to run this for 50 customers × 5,000 invoices/month each.

## Scaling to 250,000 invoices/month

**Queue-based processing**: Replace the file-based runner with a task queue (PostgreSQL-backed, using `SELECT ... FOR UPDATE SKIP LOCKED`). Each invoice becomes a row in a `pending_invoices` table. Workers poll the queue, process one invoice, and mark it complete. This gives:
- Resumability across crashes without file-based tracking
- Horizontal scaling: add more workers on more machines
- Priority queues: month-end invoices processed first
- Dead letter handling: invoices that fail 3 times go to a human review queue

**Customer isolation**: Each customer gets their own queue partition. One customer's volume spike doesn't block another. Rate limits are per-customer to prevent one noisy customer from exhausting the LLM budget.

**Connection pooling**: Replace per-thread connections with PgBouncer for PostgreSQL and a shared httpx connection pool for the ERP. At 250K invoices/month, we'd have ~100 concurrent workers.

## Cost management

Current cost: ~₹0.32/invoice with Claude Haiku 5.5. At 250K/month: ~₹80,000/month.

**Optimizations**:
- Use a smaller model (Nova Micro at ₹0.03/invoice) for simple invoices with clean formatting, fall back to Haiku for messy ones
- Cache vendor lookups: vendors don't change often; a 1-hour TTL cache on `get_vendor` saves ~40% of ERP calls
- Batch similar invoices: same vendor + same PO template → reuse the extraction schema
- Prompt caching: Bedrock and Anthropic API support prompt caching; the system prompt is identical across all invoices

**Budget alerts**: Track cost per customer per day. Alert if a customer's average cost/invoice exceeds ₹1 (indicates the model is retrying or producing bad extractions).

## Monitoring

**Dashboards I'd build** (Grafana + PostgreSQL):
- Decision distribution by customer (approve/hold/reject %)
- Cost and latency per invoice (p50, p95, p99)
- Error rate by step type (LLM failures, ERP timeouts, budget exceeded)
- Duplicate action rate (should always be 0)
- Reason code breakdown over time (sudden spike in `price_mismatch` suggests a PO data issue)

**Alerts**:
- Any `release_payment` call in the ERP log → critical, page immediately
- Duplicate action rate > 0 → high, investigate retries
- `needs_human` rate > 10% → medium, check if LLM extraction quality degraded
- Average cost/invoice > ₹2 → medium, model may be looping
- Latency p95 > 30s → low, check ERP or model provider health

## Model version changes

When the model provider ships a new version:
1. Run the dev set with the new model, compare scores
2. If accuracy drops > 2%, stay on the old version
3. If accuracy holds, run 200 hidden-equivalent invoices in shadow mode (process but don't act)
4. Compare decisions side-by-side before switching

The deterministic rules engine makes this safe: even if the model extracts slightly differently, the rules catch obvious errors. The risk is in extraction quality, not in decision logic.

## What happens when the model provider is down for an hour

- The harness catches LLM exceptions and flags invoices as `needs_human`
- The queue retries failed invoices with exponential backoff (1min, 5min, 15min, 1hr)
- After 1 hour of failures, alert the team
- Invoices held as `needs_human` go to a human review queue — AP clerks can process them manually
- When the provider recovers, the queue drains automatically
- No invoices are lost: they stay in the queue until processed or manually resolved

## Security in production

- API keys in a secrets manager (AWS Secrets Manager / HashiCorp Vault), never in env files
- Invoice text is PII: encrypt at rest in PostgreSQL, mask in logs
- The tool allowlist is enforced in code, not in the prompt — `release_payment` cannot be called even if the model is jailbroken
- Traces retain request/response for 90 days (audit requirement), then archive to cold storage
- Network policy: the harness can reach the ERP and the LLM provider, nothing else
