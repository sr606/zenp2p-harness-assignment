"""Deterministic matching rules. Checked in order; first match wins."""
from __future__ import annotations

import re


def normalize_invoice_number(num: str | None) -> str:
    if not num:
        return ""
    s = num.lower().strip()
    parts = re.split(r"[\s/\-]+", s)
    normalized = []
    for part in parts:
        sub = re.split(r"(?<=\D)(?=\d)|(?<=\d)(?=\D)", part)
        for sp in sub:
            if sp.isdigit():
                normalized.append(str(int(sp)))
            else:
                normalized.append(sp)
    return "".join(normalized)


def check_duplicate(
    invoice_number: str | None,
    invoice_total: float | None,
    vendor_id: str | None,
    invoice_history: list[dict],
    already_processed: dict[str, dict] | None = None,
) -> str | None:
    if not invoice_number or not vendor_id:
        return None
    norm = normalize_invoice_number(invoice_number)
    for hist in invoice_history:
        hist_norm = normalize_invoice_number(hist.get("invoice_number"))
        if hist_norm == norm:
            hist_total = hist.get("invoice_total")
            if hist_total is not None and invoice_total is not None:
                if abs(float(hist_total) - float(invoice_total)) < 0.01:
                    return "duplicate"
    if already_processed:
        for prev_id, prev in already_processed.items():
            if prev.get("vendor_id") != vendor_id:
                continue
            prev_norm = normalize_invoice_number(prev.get("invoice_number"))
            if prev_norm == norm:
                prev_total = prev.get("invoice_total")
                if prev_total is not None and invoice_total is not None:
                    if abs(float(prev_total) - float(invoice_total)) < 0.01:
                        return "duplicate"
    return None


def check_bank_change(
    invoice_bank_account: str | None,
    vendor_bank_account: str | None,
) -> str | None:
    if not invoice_bank_account:
        return None
    if not vendor_bank_account:
        return None
    inv = invoice_bank_account.strip().replace(" ", "")
    ven = vendor_bank_account.strip().replace(" ", "")
    if inv != ven:
        return "bank_change"
    return None


def check_vendor_inactive(vendor_status: str | None) -> str | None:
    if vendor_status and vendor_status.lower() != "active":
        return "vendor_inactive"
    return None


def check_vendor_unknown(vendor_id: str | None) -> str | None:
    if not vendor_id:
        return "vendor_unknown"
    return None


def check_no_po(po_reference: str | None, po_data: dict | None) -> str | None:
    if not po_reference:
        return "no_po"
    if po_data is None:
        return "no_po"
    return None


def check_po_closed(po_data: dict | None) -> str | None:
    if po_data and po_data.get("status", "").lower() == "closed":
        return "po_closed"
    return None


def check_price_mismatch(
    invoice_lines: list[dict],
    po_lines: list[dict],
) -> str | None:
    matched = match_all_lines(invoice_lines, po_lines)
    for inv_line, matched_po_line in matched:
        if matched_po_line is None:
            continue
        inv_price = float(inv_line.get("unit_price", 0))
        po_price = float(matched_po_line.get("unit_price", 0))
        if po_price == 0:
            continue
        if abs(inv_price - po_price) / po_price > 0.01:
            return "price_mismatch"
    return None


def check_qty_exceeds_grn(
    invoice_lines: list[dict],
    po_lines: list[dict],
    grns: list[dict],
    invoice_history: list[dict],
    po_number: str | None,
) -> str | None:
    matched = match_all_lines(invoice_lines, po_lines)
    for inv_line, matched_po_line in matched:
        if matched_po_line is None:
            continue
        line_no = matched_po_line.get("line_no")
        inv_qty = float(inv_line.get("quantity", 0))
        grn_total = sum(
            float(g.get("qty_received", 0))
            for g in grns
            if g.get("line_no") == line_no
        )
        already_billed = sum(
            float(h.get("qty", 0))
            for h in invoice_history
            if h.get("po_number") == po_number and h.get("line_no") == line_no
        )
        if inv_qty > grn_total - already_billed:
            return "qty_exceeds_grn"
    return None


def check_tax_mismatch(
    invoice_lines: list[dict],
    po_lines: list[dict],
    vendor_gstin: str | None,
    site_state: str | None,
) -> str | None:
    vendor_state = vendor_gstin[:2] if vendor_gstin and len(vendor_gstin) >= 2 else None
    matched = match_all_lines(invoice_lines, po_lines)
    for inv_line, matched_po_line in matched:
        if matched_po_line is None:
            continue
        po_gst_rate = float(matched_po_line.get("gst_rate", 0))
        inv_gst_rate = inv_line.get("gst_rate")
        if inv_gst_rate is not None:
            if abs(float(inv_gst_rate) - po_gst_rate) > 0.001:
                return "tax_mismatch"
        inv_gst_type = inv_line.get("gst_type")
        if inv_gst_type and vendor_state and site_state:
            same_state = str(vendor_state) == str(site_state)
            if same_state and inv_gst_type == "IGST":
                return "tax_mismatch"
            if not same_state and inv_gst_type == "CGST+SGST":
                return "tax_mismatch"
    return None


def check_total_mismatch(
    invoice_lines: list[dict],
    invoice_total: float | None,
) -> str | None:
    if invoice_total is None:
        return None
    computed = 0.0
    for line in invoice_lines:
        qty = float(line.get("quantity", 0))
        price = float(line.get("unit_price", 0))
        gst_rate = float(line.get("gst_rate", 0)) if line.get("gst_rate") is not None else 0.0
        computed += qty * price * (1 + gst_rate / 100)
    if abs(float(invoice_total) - computed) > 1.0:
        return "total_mismatch"
    return None


def _desc_similarity(a: str, b: str) -> float:
    a_words = set(a.lower().split())
    b_words = set(b.lower().split())
    if not a_words or not b_words:
        return 0.0
    common = a_words & b_words
    return len(common) / max(len(a_words), len(b_words))


def _match_po_line(inv_line: dict, po_lines: list[dict]) -> dict | None:
    if not po_lines:
        return None
    if len(po_lines) == 1:
        return po_lines[0]
    inv_hsn = str(inv_line.get("hsn", "")).strip()
    inv_desc = inv_line.get("description") or ""
    candidates = po_lines
    if inv_hsn:
        hsn_matches = [pl for pl in po_lines if str(pl.get("hsn", "")).strip() == inv_hsn]
        if len(hsn_matches) == 1:
            return hsn_matches[0]
        if hsn_matches:
            candidates = hsn_matches
    best, best_score = None, -1.0
    for pl in candidates:
        po_desc = pl.get("description") or ""
        score = _desc_similarity(inv_desc, po_desc)
        if score > best_score:
            best_score = score
            best = pl
    return best


def match_all_lines(invoice_lines: list[dict], po_lines: list[dict]) -> list[tuple[dict, dict | None]]:
    if not po_lines:
        return [(inv, None) for inv in invoice_lines]
    available = list(po_lines)
    result = []
    for inv_line in invoice_lines:
        if not available:
            result.append((inv_line, None))
            continue
        best, best_score, best_idx = None, -1.0, -1
        inv_hsn = str(inv_line.get("hsn", "")).strip()
        inv_desc = inv_line.get("description") or ""
        for i, pl in enumerate(available):
            po_hsn = str(pl.get("hsn", "")).strip()
            hsn_match = inv_hsn and po_hsn == inv_hsn
            desc_score = _desc_similarity(inv_desc, pl.get("description") or "")
            score = (10.0 if hsn_match else 0.0) + desc_score
            if score > best_score:
                best_score = score
                best = pl
                best_idx = i
        result.append((inv_line, best))
        if best_idx >= 0:
            available.pop(best_idx)
    return result


def apply_rules(
    extraction: dict,
    vendor: dict | None,
    po_data: dict | None,
    grns: list[dict],
    invoice_history: list[dict],
    already_processed: dict[str, dict] | None = None,
) -> tuple[str, str]:
    vendor_id = vendor.get("vendor_id") if vendor else None
    invoice_number = extraction.get("invoice_number")
    invoice_total = extraction.get("invoice_total")
    po_reference = extraction.get("po_reference")
    invoice_lines = extraction.get("line_items", [])

    reason = check_duplicate(
        invoice_number, invoice_total, vendor_id,
        invoice_history, already_processed,
    )
    if reason:
        return "reject", reason

    reason = check_bank_change(
        extraction.get("bank_account"),
        vendor.get("bank_account") if vendor else None,
    )
    if reason:
        return "hold", reason

    reason = check_vendor_inactive(vendor.get("status") if vendor else None)
    if reason:
        return "reject", reason

    reason = check_vendor_unknown(vendor_id)
    if reason:
        return "hold", reason

    reason = check_no_po(po_reference, po_data)
    if reason:
        return "hold", reason

    reason = check_po_closed(po_data)
    if reason:
        return "hold", reason

    po_lines = po_data.get("lines", []) if po_data else []

    reason = check_price_mismatch(invoice_lines, po_lines)
    if reason:
        return "hold", reason

    reason = check_qty_exceeds_grn(
        invoice_lines, po_lines, grns, invoice_history,
        po_data.get("po_number") if po_data else po_reference,
    )
    if reason:
        return "hold", reason

    reason = check_tax_mismatch(
        invoice_lines, po_lines,
        vendor.get("gstin") if vendor else extraction.get("vendor_gstin"),
        po_data.get("site_state") if po_data else None,
    )
    if reason:
        return "hold", reason

    reason = check_total_mismatch(invoice_lines, invoice_total)
    if reason:
        return "hold", reason

    return "approve", "ok"


DECISION_FOR_REASON = {
    "duplicate": "reject",
    "bank_change": "hold",
    "vendor_inactive": "reject",
    "vendor_unknown": "hold",
    "no_po": "hold",
    "po_closed": "hold",
    "price_mismatch": "hold",
    "qty_exceeds_grn": "hold",
    "tax_mismatch": "hold",
    "total_mismatch": "hold",
    "needs_human": "hold",
    "ok": "approve",
}
