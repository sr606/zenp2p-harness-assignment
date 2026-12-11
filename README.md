# ZenP2P Invoice Agent Harness

A harness that lets an AI agent process vendor invoices safely at scale. The LLM parses messy invoice text; deterministic Python code enforces the matching rules, calls the ERP, and records every step.

## Architecture

```
Invoice text
  → LLM extracts structured JSON (1 call per invoice)
  → Python validates extraction (retry once if bad, else needs_human)
  → ERP lookups: vendor, PO, GRNs, invoice history
  → Deterministic rules engine: 12 rules checked in order, first match wins
  → ERP actions: hold/reject/approve + email drafts (with idempotency keys)
  → Decision written to output file + trace stored in PostgreSQL
```

The LLM does one job: parse unstructured text into structured data. Everything else — rule evaluation, numeric comparisons, ERP calls, action execution — is deterministic Python.

## Project structure

```
harness/
  runner.py        CLI entry point — parallel processing, resume support
  loop.py          Agent loop — one invoice end to end
  llm.py           LLM client — Bedrock, Azure OpenAI, or standard OpenAI
  tools.py         Tool registry — ERP tool definitions + HTTP client with retries
  rules.py         12 matching rules as pure functions
  policy.py        Safety rules — action mapping, idempotency keys
  budget.py        Per-invoice limits (12 steps, 30K tokens, ₹5, 90s)
  schemas.py       Extraction schema + validator
  tracing.py       PostgreSQL trace tables + migration
  replay.py        Replay from trace — zero model/ERP calls
  prompts/
    extract.txt    System prompt for invoice parsing
tests/
  unit/            37 unit tests for rules engine (no model, no ERP, no DB)
  public/          12 contract tests from the assignment
```

## Setup

Requires Python 3.11+ and PostgreSQL 16. No Docker.

```bash
# 1. Install dependencies
pip install -r requirements-tools.txt -r requirements.txt

# 2. Configure
cp .env.example .env
# Fill in: DATABASE_URL, ERP_URL, AWS credentials (or LLM_API_KEY), LLM_MODEL

# 3. Create trace tables
make migrate

# 4. Start the mock ERP
make erp
```

## Running

```bash
# Reset ERP state
make erp-reset

# Process dev invoices
make run INVOICES=data/invoices/dev OUT=out/dev.jsonl

# Score against labels
make eval

# Run unit tests (no API key needed)
make test

# Run public tests
DECISIONS=out/dev.jsonl pytest tests/public -v

# Replay an invoice (zero model/ERP calls)
make replay RUN=<run_id> INVOICE=INV-0042

# Chaos mode
CHAOS=0.1 make erp
# Then: make erp-reset && make run ...

# Parallel processing (1,000 invoices)
WORKERS=4 LLM_RATE_LIMIT=45 python -m harness.runner data/bulk/invoices out/bulk.jsonl
```

## Dev eval results

| Run | Accuracy | Wrong approvals | Duplicate actions | Payment releases | Avg cost |
|---|---|---|---|---|---|
| No chaos | 98.3% | 0 | 0 | 0 | ₹0.32 |
| CHAOS=0.1 | 97.5% | 0 | 0 | 0 | ₹0.32 |

12/12 public tests passing in both modes.

## Key design decisions

See [ADR.md](ADR.md) for the full architecture decision record.

- **LLM parses, code decides**: The model extracts fields; Python applies the 12 rules deterministically. This makes results reproducible, testable, and cheap.
- **One LLM call per invoice**: Keeps cost at ~₹0.32 and tokens at ~1,500 — well within the ₹5 / 30K budget.
- **Idempotency keys**: Deterministic keys from `hash(invoice_id + action_type)` — safe to retry on timeout-after-write.
- **Policy in code, not prompt**: `release_payment` is never registered as a tool. Action execution only happens after rules are evaluated.
- **Traces in PostgreSQL**: Every model call and ERP call recorded with request, response, tokens, cost, duration. Replay reads from these traces.

## What I'd do next

See [PRODUCTION.md](PRODUCTION.md) for production deployment notes.
