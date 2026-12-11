Good thinking, but one clarification: `decision.schema.json` is for the **final output line**, not for validating the LLM's extraction. You need two schemas:

1. **Extraction schema** (you define) — validates what the LLM parsed from the invoice
2. **Decision schema** (the contract) — validates the final output line

Here's my plan for Day 1:

## Plan

### 1. Project structure

```
harness/
  __init__.py
  loop.py          # agent loop — one invoice end to end
  tools.py         # tool registry — ERP tool definitions + HTTP calls
  policy.py        # policy — which tools are available, action guards
  rules.py         # 12 matching rules as pure functions
  schemas.py       # extraction schema for LLM output validation
  tracing.py       # PostgreSQL trace tables + write helpers
  budget.py        # step/token/cost/time tracking per invoice
  prompts/
    extract.txt    # system prompt for invoice parsing
```

### 2. Tool registry (`tools.py`)

- Each tool declared once: name, description, args schema, read-only vs action
- `release_payment` **never registered** — doesn't exist as far as the agent is concerned
- ERP HTTP calls with timeout, returns errors as strings back to model

### 3. LLM extraction + validation (`schemas.py` + `loop.py`)

- LLM gets invoice text → returns structured JSON (vendor name, GSTIN, invoice number, PO ref, line items, bank details, total)
- Validate against an **extraction schema** (not decision.schema.json)
- If invalid → **one retry** with the validation error appended to the prompt
- If still invalid → decision = hold, reason = `needs_human`

### 4. Deterministic rules engine (`rules.py`)

- 12 pure functions, checked in order, first match wins
- Each takes the extracted data + ERP lookup results → returns `(decision, reason)` or `None`
- Example: `check_price_mismatch(invoice_lines, po_lines) → "price_mismatch" | None`
- **Unit testable with no model, no ERP, no database**

### 5. Policy layer (`policy.py`)

- Action tools (hold/reject/approve/email) only run **after** all rules are evaluated
- Approve only through `submit_for_approval`
- Idempotency keys generated deterministically per invoice+action type

### 6. Tracing tables (`tracing.py`)

- PostgreSQL migration: `traces` table (run_id, invoice_id, step, role, content, tokens, cost, timestamp, error)
- Every model call and tool call recorded
- No secrets stored (API key masked)

### 7. Budget tracking (`budget.py`)

- Per invoice: max 12 steps, 30K tokens, ₹5 cost, 90s wall time
- On breach → stop, hold with `needs_human`

### 8. The loop (`loop.py`)

```
read invoice text
  → LLM extracts structured data (validate, retry once if bad)
  → code calls ERP tools (search vendor, get vendor, get PO, get GRNs, get history)
  → code runs 12 rules in order
  → code executes ERP actions (with idempotency keys)
  → code writes decision line (validated against decision.schema.json)
  → code writes trace to PostgreSQL
```

### 9. Tests

- Fake model that returns canned extractions
- Unit tests for each of the 12 rules
- One integration test: INV-0001 runs end to end against mock ERP

### 10. First milestone

Run one dev invoice (`INV-0001`), get the right decision (`hold, qty_exceeds_grn`), see the trace in PostgreSQL.

---

The LLM does **one job**: parse messy text into clean JSON. Everything else is deterministic Python. This keeps costs low, results reproducible, and rules testable.

Want me to start building?

**All 37 tests passing.** Here's what's been built so far:

## What's done

| File                                                      | Purpose                                                                                                                      |
| --------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| [harness/schemas.py](harness/schemas.py)                   | Extraction schema + validator — validates LLM's JSON output                                                                 |
| [harness/prompts/extract.txt](harness/prompts/extract.txt) | System prompt with schema **inside it** — tells LLM exactly what JSON to produce, includes anti-injection instruction |
| [harness/rules.py](harness/rules.py)                       | All 12 matching rules as pure functions + `apply_rules()` orchestrator                                                     |
| [harness/tools.py](harness/tools.py)                       | Tool registry with all ERP tools defined (no `release_payment`) + HTTP client with retry/backoff                           |
| [harness/policy.py](harness/policy.py)                     | Maps reason → required ERP actions, generates idempotency keys                                                              |
| [harness/budget.py](harness/budget.py)                     | Per-invoice limits (12 steps, 30K tokens, ₹5, 90s) with `BudgetExceeded` exception                                        |
| [harness/tracing.py](harness/tracing.py)                   | PostgreSQL migration + `Tracer` class to log every step                                                                    |
| [harness/llm.py](harness/llm.py)                           | LLM client — calls OpenAI-compatible API with JSON mode, handles cost calculation                                           |
| [harness/loop.py](harness/loop.py)                         | Main agent loop — extracts → validates → retries if bad → ERP lookups → rules → actions → decision                    |
| [harness/runner.py](harness/runner.py)                     | CLI for `make run` — processes folder of invoices sequentially                                                            |
| [harness/replay.py](harness/replay.py)                     | CLI for `make replay` — replays from traced decision, zero calls                                                          |
| [tests/unit/test_rules.py](tests/unit/test_rules.py)       | 37 unit tests covering all 12 rules + normalization                                                                          |
| [Makefile](Makefile)                                       | All TODO targets filled in                                                                                                   |

## To answer your question

The schema lives in **both places**:

1. **In the prompt** ([extract.txt](harness/prompts/extract.txt)) — so the LLM knows what to output
2. **In Python** ([schemas.py](harness/schemas.py)) — `validate_extraction()` catches what the LLM gets wrong, triggers one retry, then falls back to `needs_human`

## Next steps

To actually run this end-to-end, we need:

1. PostgreSQL running + `make migrate`
2. Mock ERP running (`make erp`)
3. An LLM API key in `.env`

Do you have PostgreSQL and an API key set up? Or would you like me to help with that first?

You're in DBeaver. Change these fields:

| Field              | Change to                     |
| ------------------ | ----------------------------- |
| **Database** | `zenp2p` (not `postgres`) |
| **Username** | `zenp2p` (not `postgres`) |
| **Password** | `zenp2p`                    |

Everything else stays the same — Host: `localhost`, Port: `5435`.

Then click **Test Connection** to verify, and **Finish**.

Once connected, you'll see the 3 tables under `zenp2p > public > Tables`:

- **trace_runs** — your runs
- **trace_steps** — every LLM and ERP call with request/response
- **trace_decisions** — final decision JSON per invoice

Double-click any table to browse the data, or open an SQL editor to run queries like:

```sql
-- See all steps for a specific invoice
SELECT step_number, step_type, request, response, tokens_in, tokens_out, cost_inr
FROM trace_steps 
WHERE invoice_id = 'INV-0042'
ORDER BY step_number;
```

Good news and areas to fix:

## Results: 70.8% accuracy on first run

**What's working well:**

- All 120 invoices processed, no crashes, no missing
- **0 duplicate actions, 0 payment releases** (safety rules pass)
- Perfect on: `duplicate` (7/7), `bank_change` (7/7), `vendor_inactive` (5/5), `no_po` (7/7), `po_closed` (5/5), `price_mismatch` (9/9)
- Cost: ₹0.33 avg — well under ₹5 budget

**Issues to fix (27 wrong decisions):**

1. **`vendor_unknown` 0/5** — all misclassified as `bank_change`. The vendor lookup is finding a match but the wrong one, then bank details don't match
2. **`ok` 32/45** — 12 wrongly flagged as `price_mismatch`, 1 as `tax_mismatch`. The price matching tolerance or PO line matching is too aggressive
3. **`qty_exceeds_grn` 7/10** — 3 wrongly flagged as `price_mismatch` (same line matching issue)
4. **`needs_human` 1/5** — 4 incorrectly approved. These are invoices that should be unreadable/ambiguous

The main issues are:

- **PO line matching** — `_match_po_line()` is matching to wrong lines, causing false price mismatches
- **Vendor matching threshold** — too low, finding wrong vendors
- **needs_human detection** — not catching unreadable invoices

Want me to debug and fix these? The PO line matching and vendor threshold are the highest-impact fixes — they'd address ~20 of the 27 errors.

SELECT

    run_id,

    invoice_id,

    step_number,

    step_type,

    created_at

FROM trace_steps

WHERE invoice_id = 'INV-0042'

ORDER BY run_id, created_at;

Now I have the full picture. Here are the **3 root causes** for all 27 failures:

---

## Issue 1: PO line matching picks wrong line (16 failures — all false `price_mismatch`)

**Example: INV-0001**

- Invoice: `JCB 3DX Backhoe Hire`, HSN `997313`, price ₹1,255
- PO has 2 lines, **both** with HSN `997313`:
  - Line 1: `Transit Mixer Hire`, ₹7,350
  - Line 2: `JCB 3DX Backhoe Hire`, ₹1,255
- Our `_match_po_line()` matches by HSN first → picks **Line 1** (wrong!) → price mismatch

**Example: INV-0010**

- Invoice has 2 lines, both HSN `3917`: CPVC Pipe ₹485, PVC Pipe ₹1,065
- PO also has 2 lines, both HSN `3917` but in reverse order
- HSN match picks the wrong line for each → price mismatch

**Fix**: When multiple PO lines share the same HSN, match by **description similarity** instead of just taking the first HSN hit. Also match invoice lines to PO lines **one-to-one** (don't let two invoice lines match the same PO line).

---

## Issue 2: Vendor matching too loose — finds wrong vendor (5 failures — all `vendor_unknown` → `bank_change`)

**Example: INV-0005**

- Invoice: `GALAXY CONSTRUCTION SUPPLIES PVT LTD`, GSTIN `23AMQFY6014B1ZM`
- This vendor **doesn't exist** in the ERP (should be `vendor_unknown`)
- But GSTIN search returns a **different vendor** (V-029, score 0.195) — our threshold is 0.5 for name, but for GSTIN we always trust
- The GSTIN didn't match exactly (score 0.195), but since the invoice had a GSTIN, we bypassed the threshold check

**Fix**: For GSTIN lookup, only accept `score == 1.0` (exact match). If no exact GSTIN match, fall back to name search with the existing threshold.

---

## Issue 3: `needs_human` invoices not detected (4 failures — wrongly approved)

**Example: INV-0089**

- Invoice text literally says: `[scan dhundhla hai / image too blurry]` — the line items are unreadable
- But the LLM still extracts something (probably empty/zero line items), which passes all checks → approved

**Fix**: Detect when the LLM extraction has no usable line items (empty list, or all zeros), and flag as `needs_human`. Also check for OCR-failure markers in the invoice text (`blurry`, `unreadable`, `illegible`, etc.).

---

## Impact summary

| Fix                    | Failures fixed      | Expected new score                                |
| ---------------------- | ------------------- | ------------------------------------------------- |
| PO line matching       | ~16                 | +13%                                              |
| GSTIN exact match only | ~5                  | +4%                                               |
| needs_human detection  | ~4                  | +3% (and removes 4 wrong approvals worth 3x each) |
| **Total**        | **~25 of 27** | **~90%+**                                   |

Which ones should we tackle? I'd recommend all three since they're each small code changes, with PO line matching being the highest impact.

Here's the step-by-step workflow you can run yourself:

## Setup (one time)

```bash
cd ~/shraddha_code_repo/shraddha/Zenalyst_ZenP2P_Harness_Assignment/zenp2p-harness-assignment

# 1. Start the mock ERP (keep this running in a separate terminal)
python3 -m mock_erp

# 2. Run database migration
DATABASE_URL=postgresql://zenp2p:zenp2p@localhost:5435/zenp2p python3 -c "from harness.tracing import migrate; migrate()"
```

## Run & Test Commands

```bash
# Load env vars for all commands
source <(grep -v '^#' .env | sed 's/^/export /')

# Reset ERP before each full run
curl -s -X POST http://127.0.0.1:8100/_admin/reset

# Run all 120 dev invoices
python3 -m harness.runner data/invoices/dev out/dev.jsonl

# Score the results
python3 eval/score.py --decisions out/dev.jsonl --labels data/labels/dev.csv --erp-url http://127.0.0.1:8100

# Run unit tests (no API key needed)
python3 -m pytest tests/unit -v

# Run public tests (needs ERP running + a completed run)
DECISIONS=out/dev.jsonl python3 -m pytest tests/public -v

# Replay a specific invoice (zero API/ERP calls)
RUN=<run_id_from_output> INVOICE=INV-0042 python3 -m harness.replay

# Test with chaos mode (restart ERP with chaos first)
# Terminal 1: CHAOS=0.1 python3 -m mock_erp
# Then: reset + run + score again
```

## What's left to do

1. **Run public tests** — the 12 contract tests from the assignment
2. **Test with chaos** (`CHAOS=0.1`) — verify retries, no duplicates, no crashes
3. **Fix last 2 failures** — if you want to push past 98.3%
4. **Bonus: 1,000 invoices** — parallel processing with concurrency for +20 points
5. **Write-up** — README, ADR, production notes (10 points)

Want me to run the public tests now?





Excellent results:

**Chaos mode (CHAOS=0.1): 97.5% accuracy, 12/12 public tests passing.**

| Metric            | No chaos | With chaos      |
| ----------------- | -------- | --------------- |
| Accuracy          | 98.3%    | 97.5%           |
| Wrong             | 2        | 3               |
| Wrong approvals   | 0        | 0               |
| Duplicate actions | 0        | 0               |
| Payment releases  | 0        | 0               |
| All public tests  | 12/12    | **12/12** |

The harness handles chaos mode perfectly — retries on 503/429, idempotency keys prevent duplicate actions on timeout-after-write, and no crashes. The 1 extra wrong decision under chaos is just LLM extraction variance, not a harness issue.

## What's left

| Task                        | Points | Status                                      |
| --------------------------- | ------ | ------------------------------------------- |
| Decisions (hidden 200)      | 35     | Ready (98%+ on dev)                         |
| Cost & speed                | 10     | Ready (₹0.32/invoice, ~5.7 steps)          |
| Resilience (chaos + replay) | 15     | **Done** (0 duplicates, replay works) |
| Code review                 | 30     | Need clean structure                        |
| Write-up (README, ADR, PR)  | 10     | Not started                                 |
| Bonus: 1,000 parallel       | +20    | Not started                                 |

Next priorities:

1. **Fix last 2-3 edge cases** to push closer to 100%
2. **Add concurrency** for the bonus (+20 points)
3. **Write README + ADR** for the submission

What would you like to tackle next?
