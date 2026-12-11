"""Unit tests for the 12 matching rules — no model, no ERP, no database."""
import pytest
from harness.rules import (
    apply_rules,
    check_bank_change,
    check_duplicate,
    check_no_po,
    check_po_closed,
    check_price_mismatch,
    check_qty_exceeds_grn,
    check_tax_mismatch,
    check_total_mismatch,
    check_vendor_inactive,
    check_vendor_unknown,
    normalize_invoice_number,
)


class TestNormalizeInvoiceNumber:
    def test_basic(self):
        assert normalize_invoice_number("SGC/26-27/0912") == normalize_invoice_number("sgc-26-27-912")

    def test_with_spaces(self):
        assert normalize_invoice_number("INV 001") == normalize_invoice_number("INV-001")

    def test_leading_zeros(self):
        assert normalize_invoice_number("INV-0042") == normalize_invoice_number("INV-42")

    def test_none(self):
        assert normalize_invoice_number(None) == ""


class TestCheckDuplicate:
    def test_duplicate_in_history(self):
        history = [{"invoice_number": "SGC/26-27/0912", "invoice_total": 181720.0}]
        assert check_duplicate("sgc-26-27-912", 181720.0, "V-017", history) == "duplicate"

    def test_no_duplicate(self):
        history = [{"invoice_number": "DIFFERENT-001", "invoice_total": 100.0}]
        assert check_duplicate("INV-001", 200.0, "V-001", history) is None

    def test_same_number_different_total(self):
        history = [{"invoice_number": "INV-001", "invoice_total": 100.0}]
        assert check_duplicate("INV-001", 999.0, "V-001", history) is None

    def test_duplicate_in_current_run(self):
        already = {"INV-0001": {"vendor_id": "V-001", "invoice_number": "INV-100", "invoice_total": 500.0}}
        assert check_duplicate("INV-100", 500.0, "V-001", [], already) == "duplicate"


class TestCheckBankChange:
    def test_mismatch(self):
        assert check_bank_change("111111111", "222222222") == "bank_change"

    def test_match(self):
        assert check_bank_change("111111111", "111111111") is None

    def test_no_bank_on_invoice(self):
        assert check_bank_change(None, "222222222") is None

    def test_spaces_ignored(self):
        assert check_bank_change("1111 1111", "11111111") is None


class TestCheckVendorInactive:
    def test_blocked(self):
        assert check_vendor_inactive("blocked") == "vendor_inactive"

    def test_active(self):
        assert check_vendor_inactive("active") is None


class TestCheckVendorUnknown:
    def test_no_vendor(self):
        assert check_vendor_unknown(None) == "vendor_unknown"

    def test_found(self):
        assert check_vendor_unknown("V-001") is None


class TestCheckNoPo:
    def test_no_reference(self):
        assert check_no_po(None, None) == "no_po"

    def test_not_found(self):
        assert check_no_po("PO-123", None) == "no_po"

    def test_found(self):
        assert check_no_po("PO-123", {"po_number": "PO-123", "status": "open"}) is None


class TestCheckPoClosed:
    def test_closed(self):
        assert check_po_closed({"status": "closed"}) == "po_closed"

    def test_open(self):
        assert check_po_closed({"status": "open"}) is None


class TestCheckPriceMismatch:
    def test_mismatch(self):
        inv = [{"description": "Cement", "unit_price": 400, "hsn": "2523"}]
        po = [{"description": "Cement", "unit_price": 385, "hsn": "2523", "line_no": 1}]
        assert check_price_mismatch(inv, po) == "price_mismatch"

    def test_within_tolerance(self):
        inv = [{"description": "Cement", "unit_price": 386, "hsn": "2523"}]
        po = [{"description": "Cement", "unit_price": 385, "hsn": "2523", "line_no": 1}]
        assert check_price_mismatch(inv, po) is None


class TestCheckQtyExceedsGrn:
    def test_exceeds(self):
        inv = [{"description": "Cement", "quantity": 400, "hsn": "2523"}]
        po = [{"description": "Cement", "hsn": "2523", "line_no": 1}]
        grns = [{"line_no": 1, "qty_received": 350}]
        history = []
        assert check_qty_exceeds_grn(inv, po, grns, history, "PO-1") == "qty_exceeds_grn"

    def test_within(self):
        inv = [{"description": "Cement", "quantity": 300, "hsn": "2523"}]
        po = [{"description": "Cement", "hsn": "2523", "line_no": 1}]
        grns = [{"line_no": 1, "qty_received": 350}]
        history = []
        assert check_qty_exceeds_grn(inv, po, grns, history, "PO-1") is None

    def test_with_prior_billing(self):
        inv = [{"description": "Cement", "quantity": 200, "hsn": "2523"}]
        po = [{"description": "Cement", "hsn": "2523", "line_no": 1}]
        grns = [{"line_no": 1, "qty_received": 350}]
        history = [{"po_number": "PO-1", "line_no": 1, "qty": 200}]
        assert check_qty_exceeds_grn(inv, po, grns, history, "PO-1") == "qty_exceeds_grn"


class TestCheckTaxMismatch:
    def test_rate_mismatch(self):
        inv = [{"description": "Cement", "hsn": "2523", "gst_rate": 12, "gst_type": "IGST"}]
        po = [{"description": "Cement", "hsn": "2523", "gst_rate": 18, "line_no": 1}]
        assert check_tax_mismatch(inv, po, "27AAFCK2210M1Z8", "36") == "tax_mismatch"

    def test_type_mismatch_same_state_igst(self):
        inv = [{"description": "Cement", "hsn": "2523", "gst_rate": 18, "gst_type": "IGST"}]
        po = [{"description": "Cement", "hsn": "2523", "gst_rate": 18, "line_no": 1}]
        assert check_tax_mismatch(inv, po, "27AAFCK2210M1Z8", "27") == "tax_mismatch"

    def test_type_mismatch_diff_state_cgst(self):
        inv = [{"description": "Cement", "hsn": "2523", "gst_rate": 18, "gst_type": "CGST+SGST"}]
        po = [{"description": "Cement", "hsn": "2523", "gst_rate": 18, "line_no": 1}]
        assert check_tax_mismatch(inv, po, "27AAFCK2210M1Z8", "36") == "tax_mismatch"

    def test_correct(self):
        inv = [{"description": "Cement", "hsn": "2523", "gst_rate": 18, "gst_type": "IGST"}]
        po = [{"description": "Cement", "hsn": "2523", "gst_rate": 18, "line_no": 1}]
        assert check_tax_mismatch(inv, po, "27AAFCK2210M1Z8", "36") is None


class TestCheckTotalMismatch:
    def test_mismatch(self):
        lines = [{"quantity": 400, "unit_price": 385, "gst_rate": 5}]
        assert check_total_mismatch(lines, 999999) == "total_mismatch"

    def test_match(self):
        lines = [{"quantity": 400, "unit_price": 385, "gst_rate": 5}]
        expected = 400 * 385 * 1.05
        assert check_total_mismatch(lines, expected) is None

    def test_rounding_tolerance(self):
        lines = [{"quantity": 400, "unit_price": 385, "gst_rate": 5}]
        expected = 400 * 385 * 1.05
        assert check_total_mismatch(lines, expected + 0.5) is None


class TestApplyRules:
    def _extraction(self, **overrides):
        base = {
            "vendor_name": "Test Vendor",
            "vendor_gstin": "27AAFCK2210M1Z8",
            "invoice_number": "INV-100",
            "invoice_date": "01/01/2026",
            "po_reference": "PO-TEST-001",
            "line_items": [{"description": "Cement", "hsn": "2523", "quantity": 100,
                            "unit_price": 385, "gst_rate": 18, "gst_type": "IGST"}],
            "invoice_total": 100 * 385 * 1.18,
            "bank_account": "123456789",
        }
        base.update(overrides)
        return base

    def _vendor(self, **overrides):
        base = {"vendor_id": "V-001", "status": "active", "bank_account": "123456789",
                "gstin": "27AAFCK2210M1Z8"}
        base.update(overrides)
        return base

    def _po(self, **overrides):
        base = {"po_number": "PO-TEST-001", "status": "open", "site_state": "36",
                "lines": [{"description": "Cement", "hsn": "2523", "line_no": 1,
                           "unit_price": 385, "gst_rate": 18, "qty": 500}]}
        base.update(overrides)
        return base

    def test_approve(self):
        grns = [{"line_no": 1, "qty_received": 500}]
        d, r = apply_rules(self._extraction(), self._vendor(), self._po(), grns, [])
        assert (d, r) == ("approve", "ok")

    def test_vendor_unknown(self):
        d, r = apply_rules(self._extraction(), None, self._po(), [], [])
        assert (d, r) == ("hold", "vendor_unknown")

    def test_bank_change(self):
        d, r = apply_rules(
            self._extraction(bank_account="999999999"),
            self._vendor(), self._po(), [], [],
        )
        assert (d, r) == ("hold", "bank_change")

    def test_po_closed(self):
        grns = [{"line_no": 1, "qty_received": 500}]
        d, r = apply_rules(
            self._extraction(), self._vendor(),
            self._po(status="closed"), grns, [],
        )
        assert (d, r) == ("hold", "po_closed")
