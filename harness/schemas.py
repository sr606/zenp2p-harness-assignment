from __future__ import annotations

EXTRACTION_SCHEMA = {
    "type": "object",
    "required": ["vendor_name", "invoice_number", "invoice_date", "line_items", "invoice_total"],
    "additionalProperties": False,
    "properties": {
        "vendor_name": {"type": ["string", "null"]},
        "vendor_gstin": {"type": ["string", "null"]},
        "invoice_number": {"type": ["string", "null"]},
        "invoice_date": {"type": ["string", "null"]},
        "po_reference": {"type": ["string", "null"]},
        "line_items": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["description", "quantity", "unit_price"],
                "properties": {
                    "description": {"type": "string"},
                    "hsn": {"type": ["string", "null"]},
                    "quantity": {"type": "number"},
                    "unit": {"type": ["string", "null"]},
                    "unit_price": {"type": "number"},
                    "amount": {"type": ["number", "null"]},
                    "gst_rate": {"type": ["number", "null"]},
                    "gst_type": {
                        "type": ["string", "null"],
                        "enum": ["CGST+SGST", "IGST", None],
                    },
                    "gst_amount": {"type": ["number", "null"]},
                },
            },
        },
        "invoice_total": {"type": ["number", "null"]},
        "bank_account": {"type": ["string", "null"]},
        "bank_ifsc": {"type": ["string", "null"]},
        "bank_name": {"type": ["string", "null"]},
    },
}


def validate_extraction(data: dict) -> list[str]:
    errors = []
    for field in EXTRACTION_SCHEMA["required"]:
        if field not in data:
            errors.append(f"missing required field: {field}")
    if "line_items" in data:
        if not isinstance(data["line_items"], list):
            errors.append("line_items must be a list")
        else:
            for i, item in enumerate(data["line_items"]):
                for f in ("description", "quantity", "unit_price"):
                    if f not in item:
                        errors.append(f"line_items[{i}] missing {f}")
                if "quantity" in item and not isinstance(item["quantity"], (int, float)):
                    errors.append(f"line_items[{i}].quantity must be a number")
                if "unit_price" in item and not isinstance(item["unit_price"], (int, float)):
                    errors.append(f"line_items[{i}].unit_price must be a number")
    if "invoice_total" in data and data["invoice_total"] is not None:
        if not isinstance(data["invoice_total"], (int, float)):
            errors.append("invoice_total must be a number")
    return errors
