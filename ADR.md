# Architecture Decision Record

## Context

ZenP2P processes thousands of vendor invoices per month for construction companies. An AI agent reads each invoice, looks up the PO and vendor in the ERP, and decides: approve, hold, or reject. The agent works in demos but fails at scale — timeouts cause duplicate actions, broken JSON crashes runs, prompt injection tricks the model, and nothing is auditable.

This harness is the infrastructure around the model that makes it safe, measurable, and debuggable.

## Decision 1: LLM parses, code decides

**Choice**: The LLM extracts structured data from invoice text. All 12 matching rules run as deterministic Python functions.

**Alternatives considered**:
- Let the LLM make the decision end-to-end (agent-style with tool calls)
- Hybrid: LLM proposes, code validates

**Why this approach**:
- Deterministic rules produce the same result every run (`make eval` is repeatable)
- Numeric comparisons (price >1%, qty math, total math) are exact — no hallucination risk
- Each rule is a pure function, unit-testable without a model or database
- One LLM call per invoice keeps cost at ~₹0.32 (vs 5-10 calls for an agent loop)
- Rules are auditable: the code IS the specification

**Trade-off**: Less flexible for ambiguous cases. If a rule needs judgment (e.g., fuzzy vendor matching), that logic lives in code with heuristics rather than the model. This is acceptable because the rules are well-defined in the assignment.

## Decision 2: Deterministic idempotency keys

**Choice**: Idempotency keys are `sha256(invoice_id + action_type)[:16]`.

**Alternatives considered**:
- Random UUID per attempt
- Counter-based keys

**Why**: A timeout-after-write (504) means the ERP recorded the action but we didn't get the response. On retry, the same key returns the cached response instead of creating a duplicate. Random UUIDs would create duplicates on retry. The key is deterministic from the invoice and action, so even across process restarts, the same invoice produces the same key.

## Decision 3: Per-invoice resource isolation in concurrent mode

**Choice**: Each worker thread creates its own LLM client, ERP client, and database connection.

**Alternatives considered**:
- Shared clients with thread locks
- asyncio with connection pooling

**Why**: Thread-local resources avoid contention and simplify error handling. If one invoice's ERP connection times out, it doesn't affect other workers. The overhead of extra connections is negligible compared to LLM latency (~2s per call). We chose threads over asyncio because the ERP client (httpx) and boto3 are synchronous.

## Decision 4: Vendor lookup strategy

**Choice**: GSTIN exact match first (score == 1.0 only). If no GSTIN on invoice, fall back to name matching with a 0.6 similarity threshold.

**Alternatives considered**:
- Always trust the top search result
- Use the LLM to disambiguate vendor matches

**Why**: The ERP's vendor search returns fuzzy matches even for GSTINs that don't exist. A GSTIN printed on an invoice is a strong identifier — if it doesn't match exactly, the vendor is unknown. Name matching needs a threshold because OCR errors and abbreviations make exact matching unreliable. 0.6 was tuned against the dev set.

## Decision 5: PO line matching with one-to-one assignment

**Choice**: Match invoice lines to PO lines using HSN + description similarity, with one-to-one assignment (each PO line used at most once).

**Alternatives considered**:
- Match by HSN only (first match wins)
- Match by line position

**Why**: Multiple PO lines can share the same HSN (e.g., two items both classified as "997313 Equipment Hire"). Matching by HSN alone picks the wrong line, causing false price mismatches. Description similarity resolves ambiguity, and one-to-one assignment prevents two invoice lines from claiming the same PO line.

## Decision 6: PostgreSQL for traces (not SQLite)

**Choice**: Traces stored in PostgreSQL with indexed tables for run and invoice lookup.

**Why**: The assignment requires PostgreSQL 16. Traces need concurrent write access from multiple worker threads. PostgreSQL handles this natively; SQLite would require write serialization. The trace schema supports the replay feature: given a run_id and invoice_id, we can retrieve the stored decision without any model or ERP calls.

## Decision 7: Unreadable invoice detection

**Choice**: Check for OCR failure markers in invoice text ("blurry", "dhundhla", "unreadable") and empty/invalid line items in the extraction. Flag as `needs_human`.

**Why**: Some invoices contain explicit markers that the scan failed. Others produce extractions with no valid line items. In both cases, proceeding would produce a wrong decision. Holding with `needs_human` is the safe fallback — a wrong hold costs a day, a wrong approval costs lakhs.

## What I decided against

- **Agent framework** (LangChain, CrewAI): adds abstraction without value here. The loop is simple enough to own directly, and the reviewer needs to see the control flow.
- **Prompt-based rules**: "Check if the price matches the PO" in the prompt is not auditable, not testable, and not deterministic.
- **Shared mutable state for duplicate detection across threads**: Race conditions make this unreliable. Instead, each thread gets a snapshot of already-processed invoices at the time it starts.
