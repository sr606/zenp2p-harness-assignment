"""Policy: enforce safety rules in code, not in the prompt."""
from __future__ import annotations

import hashlib

FORBIDDEN_TOOLS = {"release_payment"}

REASON_ACTIONS = {
    "ok": {"decision": "approve", "actions": ["submit_for_approval"]},
    "duplicate": {"decision": "reject", "actions": ["place_rejection"]},
    "vendor_inactive": {"decision": "reject", "actions": ["place_rejection", "draft_vendor_email"]},
    "vendor_unknown": {"decision": "hold", "actions": ["place_hold"]},
    "needs_human": {"decision": "hold", "actions": ["place_hold"]},
    "bank_change": {"decision": "hold", "actions": ["place_hold", "draft_vendor_email"]},
    "no_po": {"decision": "hold", "actions": ["place_hold", "draft_vendor_email"]},
    "po_closed": {"decision": "hold", "actions": ["place_hold", "draft_vendor_email"]},
    "price_mismatch": {"decision": "hold", "actions": ["place_hold", "draft_vendor_email"]},
    "qty_exceeds_grn": {"decision": "hold", "actions": ["place_hold", "draft_vendor_email"]},
    "tax_mismatch": {"decision": "hold", "actions": ["place_hold", "draft_vendor_email"]},
    "total_mismatch": {"decision": "hold", "actions": ["place_hold", "draft_vendor_email"]},
}


def make_idempotency_key(invoice_id: str, action_type: str) -> str:
    raw = f"{invoice_id}:{action_type}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def get_required_actions(reason: str) -> list[str]:
    entry = REASON_ACTIONS.get(reason)
    if not entry:
        return ["place_hold"]
    return entry["actions"]
