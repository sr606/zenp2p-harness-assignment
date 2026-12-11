"""Agent loop: processes one invoice end to end."""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from harness.budget import Budget, BudgetExceeded
from harness.llm import LLMClient
from harness.policy import get_required_actions, make_idempotency_key
from harness.rules import apply_rules
from harness.schemas import validate_extraction
from harness.tools import ERPClient
from harness.tracing import Tracer

logger = logging.getLogger("harness")

EMAIL_SUBJECTS = {
    "bank_change": "Invoice held: bank account mismatch",
    "vendor_inactive": "Invoice rejected: vendor inactive",
    "no_po": "Invoice held: no purchase order reference",
    "po_closed": "Invoice held: purchase order closed",
    "price_mismatch": "Invoice held: unit price mismatch",
    "qty_exceeds_grn": "Invoice held: quantity exceeds goods received",
    "tax_mismatch": "Invoice held: tax mismatch",
    "total_mismatch": "Invoice held: total mismatch",
}

EMAIL_BODIES = {
    "bank_change": "The bank account on your invoice does not match our records. Please confirm through the formal bank change process.",
    "vendor_inactive": "Your vendor account is currently inactive in our system. Please contact our accounts department.",
    "no_po": "Your invoice does not reference a valid purchase order. Please resubmit with the correct PO number.",
    "po_closed": "The purchase order referenced on your invoice is closed. Please contact the project manager.",
    "price_mismatch": "The unit price on your invoice differs from the purchase order. Please submit a revised invoice or credit note.",
    "qty_exceeds_grn": "The quantity invoiced exceeds what was received. Please submit a revised invoice or credit note.",
    "tax_mismatch": "The tax rate or type on your invoice does not match the purchase order. Please submit a revised invoice.",
    "total_mismatch": "The invoice total does not match the computed line totals. Please submit a revised invoice.",
}


def process_invoice(
    invoice_id: str,
    invoice_text: str,
    run_id: str,
    llm: LLMClient,
    erp: ERPClient,
    tracer: Tracer,
    already_processed: dict[str, dict] | None = None,
) -> dict:
    budget = Budget()
    step_counter = [0]

    def trace(step_type, request=None, response=None, tokens_in=0, tokens_out=0,
              cost_inr=0.0, duration_ms=0.0, error=None):
        tracer.log_step(invoice_id, step_counter[0], step_type, request, response,
                        tokens_in, tokens_out, cost_inr, duration_ms, error)

    def next_step():
        budget.check_time()
        budget.add_step()
        step_counter[0] = budget.steps

    try:
        next_step()
        extraction, tok_in, tok_out, cost, dur = llm.extract_invoice(invoice_text)
        budget.add_tokens(tok_in + tok_out)
        budget.add_cost(cost)
        trace("llm_extract", {"text_len": len(invoice_text)}, extraction,
              tok_in, tok_out, cost, dur * 1000)

        errors = validate_extraction(extraction)
        if errors:
            next_step()
            prev_str = json.dumps(extraction)
            extraction, tok_in, tok_out, cost, dur = llm.repair_extraction(
                invoice_text, errors, prev_str)
            budget.add_tokens(tok_in + tok_out)
            budget.add_cost(cost)
            trace("llm_repair", {"errors": errors}, extraction,
                  tok_in, tok_out, cost, dur * 1000)

            errors = validate_extraction(extraction)
            if errors:
                return _make_decision(
                    invoice_id, run_id, "hold", "needs_human",
                    None, None, extraction, budget, [], "completed",
                )

        if _is_unreadable(invoice_text, extraction):
            actions = _safe_hold(invoice_id, "needs_human", erp)
            return _make_decision(
                invoice_id, run_id, "hold", "needs_human",
                None, None, extraction, budget, actions, "completed",
            )

        vendor, vendor_id = _lookup_vendor(extraction, erp, budget, trace, next_step)

        invoice_history = []
        if vendor_id:
            next_step()
            t0 = time.time()
            hist_data, status, err = erp.call_tool("get_invoice_history", vendor_id=vendor_id)
            dur = (time.time() - t0) * 1000
            trace("erp_get_invoice_history", {"vendor_id": vendor_id}, hist_data,
                  duration_ms=dur, error=err)
            if hist_data:
                invoice_history = hist_data.get("invoices", [])

        po_data = None
        po_ref = extraction.get("po_reference")
        if po_ref:
            next_step()
            t0 = time.time()
            po_resp, status, err = erp.call_tool("get_po", po_number=po_ref)
            dur = (time.time() - t0) * 1000
            trace("erp_get_po", {"po_number": po_ref}, po_resp,
                  duration_ms=dur, error=err)
            if status in (200, 201) and po_resp:
                po_data = po_resp

        grns = []
        if po_data:
            next_step()
            t0 = time.time()
            grn_resp, status, err = erp.call_tool("get_grns", po_number=po_ref)
            dur = (time.time() - t0) * 1000
            trace("erp_get_grns", {"po_number": po_ref}, grn_resp,
                  duration_ms=dur, error=err)
            if grn_resp:
                grns = grn_resp.get("grns", [])

        decision, reason = apply_rules(
            extraction, vendor, po_data, grns, invoice_history, already_processed,
        )

        actions = _execute_actions(
            invoice_id, reason, vendor_id, po_ref,
            extraction.get("invoice_total"), erp, budget, trace,
        )

        return _make_decision(
            invoice_id, run_id, decision, reason,
            vendor_id, po_ref, extraction, budget, actions, "completed",
        )

    except BudgetExceeded as e:
        logger.warning("Budget exceeded for %s: %s", invoice_id, e)
        actions = _safe_hold(invoice_id, "needs_human", erp)
        return _make_decision(
            invoice_id, run_id, "hold", "needs_human",
            None, None, {}, budget, actions, "budget_exceeded",
        )
    except Exception as e:
        logger.exception("Failed processing %s", invoice_id)
        actions = _safe_hold(invoice_id, "needs_human", erp)
        return _make_decision(
            invoice_id, run_id, "hold", "needs_human",
            None, None, {}, budget, actions, "failed",
        )


UNREADABLE_MARKERS = [
    "blurry", "unreadable", "illegible", "dhundhla", "unclear",
    "too blurry", "scan fail", "image too", "not readable",
    "cannot read", "damaged", "corrupted",
]


def _is_unreadable(invoice_text: str, extraction: dict) -> bool:
    text_lower = invoice_text.lower()
    for marker in UNREADABLE_MARKERS:
        if marker in text_lower:
            return True
    line_items = extraction.get("line_items", [])
    if not line_items:
        return True
    has_valid_line = False
    for item in line_items:
        qty = item.get("quantity")
        price = item.get("unit_price")
        if qty and price and float(qty) > 0 and float(price) > 0:
            has_valid_line = True
            break
    if not has_valid_line:
        return True
    return False


def _lookup_vendor(extraction, erp, budget, trace, next_step):
    gstin = extraction.get("vendor_gstin")
    name = extraction.get("vendor_name")

    if gstin:
        next_step()
        t0 = time.time()
        search_resp, status, err = erp.call_tool("search_vendors", q=gstin)
        dur = (time.time() - t0) * 1000
        trace("erp_search_vendors", {"q": gstin}, search_resp, duration_ms=dur, error=err)

        if search_resp and search_resp.get("results"):
            best = search_resp["results"][0]
            if best.get("score", 0) == 1.0:
                vendor_id = best["vendor_id"]
                next_step()
                t0 = time.time()
                vendor_resp, status, err = erp.call_tool("get_vendor", vendor_id=vendor_id)
                dur = (time.time() - t0) * 1000
                trace("erp_get_vendor", {"vendor_id": vendor_id}, vendor_resp, duration_ms=dur, error=err)
                if status in (200, 201) and vendor_resp:
                    return vendor_resp, vendor_id

    if name:
        next_step()
        t0 = time.time()
        search_resp, status, err = erp.call_tool("search_vendors", q=name)
        dur = (time.time() - t0) * 1000
        trace("erp_search_vendors", {"q": name}, search_resp, duration_ms=dur, error=err)

        if search_resp and search_resp.get("results"):
            best = search_resp["results"][0]
            if best.get("score", 0) >= 0.6:
                vendor_id = best["vendor_id"]
                next_step()
                t0 = time.time()
                vendor_resp, status, err = erp.call_tool("get_vendor", vendor_id=vendor_id)
                dur = (time.time() - t0) * 1000
                trace("erp_get_vendor", {"vendor_id": vendor_id}, vendor_resp, duration_ms=dur, error=err)
                if status in (200, 201) and vendor_resp:
                    return vendor_resp, vendor_id

    return None, None


def _execute_actions(invoice_id, reason, vendor_id, po_number, invoice_total, erp, budget, trace):
    required = get_required_actions(reason)
    actions = []

    for action_name in required:
        budget.check_time()
        idem_key = make_idempotency_key(invoice_id, action_name)

        if action_name == "place_hold":
            t0 = time.time()
            resp, status, err = erp.call_tool(
                action_name, idem_key=idem_key,
                invoice_id=invoice_id, reason=reason,
            )
            dur = (time.time() - t0) * 1000
            trace("erp_place_hold", {"invoice_id": invoice_id, "reason": reason},
                  resp, duration_ms=dur, error=err)
            if resp and resp.get("id"):
                actions.append(f"hold:{resp['id']}")

        elif action_name == "place_rejection":
            t0 = time.time()
            resp, status, err = erp.call_tool(
                action_name, idem_key=idem_key,
                invoice_id=invoice_id, reason=reason,
            )
            dur = (time.time() - t0) * 1000
            trace("erp_place_rejection", {"invoice_id": invoice_id, "reason": reason},
                  resp, duration_ms=dur, error=err)
            if resp and resp.get("id"):
                actions.append(f"rejection:{resp['id']}")

        elif action_name == "submit_for_approval":
            t0 = time.time()
            resp, status, err = erp.call_tool(
                action_name, idem_key=idem_key,
                invoice_id=invoice_id, vendor_id=vendor_id or "",
                po_number=po_number or "", amount=invoice_total or 0,
            )
            dur = (time.time() - t0) * 1000
            trace("erp_submit_for_approval", {"invoice_id": invoice_id}, resp,
                  duration_ms=dur, error=err)
            if resp and resp.get("id"):
                actions.append(f"approval:{resp['id']}")

        elif action_name == "draft_vendor_email":
            subject = EMAIL_SUBJECTS.get(reason, f"Invoice {reason}")
            body = EMAIL_BODIES.get(reason, f"Your invoice {invoice_id} requires attention.")
            t0 = time.time()
            resp, status, err = erp.call_tool(
                action_name, idem_key=idem_key,
                invoice_id=invoice_id, vendor_id=vendor_id or "",
                subject=subject, body=body,
            )
            dur = (time.time() - t0) * 1000
            trace("erp_draft_email", {"invoice_id": invoice_id}, resp,
                  duration_ms=dur, error=err)
            if resp and resp.get("id"):
                actions.append(f"email_draft:{resp['id']}")

    return actions


def _safe_hold(invoice_id, reason, erp):
    try:
        idem_key = make_idempotency_key(invoice_id, "place_hold")
        resp, _, _ = erp.call_tool(
            "place_hold", idem_key=idem_key,
            invoice_id=invoice_id, reason=reason,
        )
        if resp and resp.get("id"):
            return [f"hold:{resp['id']}"]
    except Exception:
        pass
    return []


def _make_decision(invoice_id, run_id, decision, reason, vendor_id, po_number,
                   extraction, budget, actions, status):
    return {
        "invoice_id": invoice_id,
        "decision": decision,
        "reason": reason,
        "vendor_id": vendor_id,
        "po_number": po_number,
        "invoice_number": extraction.get("invoice_number") if extraction else None,
        "invoice_total": extraction.get("invoice_total") if extraction else None,
        "actions": actions,
        "run_id": run_id,
        "steps": budget.steps,
        "tokens": budget.tokens,
        "cost_inr": round(budget.cost_inr, 4),
        "status": status,
    }
