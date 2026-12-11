"""Tool registry: ERP tool definitions and HTTP client with retries."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass
class ToolDef:
    name: str
    description: str
    method: str
    path_template: str
    is_action: bool
    params: list[str] | None = None
    body_fields: list[str] | None = None


TOOLS: dict[str, ToolDef] = {
    "search_vendors": ToolDef(
        name="search_vendors",
        description="Find vendors by name or GSTIN",
        method="GET", path_template="/vendors?q={q}",
        is_action=False, params=["q"],
    ),
    "get_vendor": ToolDef(
        name="get_vendor",
        description="Get vendor details by ID",
        method="GET", path_template="/vendors/{vendor_id}",
        is_action=False, params=["vendor_id"],
    ),
    "get_po": ToolDef(
        name="get_po",
        description="Get purchase order with lines",
        method="GET", path_template="/pos/{po_number}",
        is_action=False, params=["po_number"],
    ),
    "get_grns": ToolDef(
        name="get_grns",
        description="Get goods receipt notes for a PO",
        method="GET", path_template="/grns?po={po_number}",
        is_action=False, params=["po_number"],
    ),
    "get_invoice_history": ToolDef(
        name="get_invoice_history",
        description="Get previously processed invoices for a vendor",
        method="GET", path_template="/invoices?vendor_id={vendor_id}",
        is_action=False, params=["vendor_id"],
    ),
    "place_hold": ToolDef(
        name="place_hold",
        description="Place a hold on an invoice",
        method="POST", path_template="/holds",
        is_action=True, body_fields=["invoice_id", "reason"],
    ),
    "place_rejection": ToolDef(
        name="place_rejection",
        description="Reject an invoice",
        method="POST", path_template="/rejections",
        is_action=True, body_fields=["invoice_id", "reason"],
    ),
    "submit_for_approval": ToolDef(
        name="submit_for_approval",
        description="Submit invoice for payment approval",
        method="POST", path_template="/approvals",
        is_action=True, body_fields=["invoice_id", "vendor_id", "po_number", "amount"],
    ),
    "draft_vendor_email": ToolDef(
        name="draft_vendor_email",
        description="Draft an email to the vendor",
        method="POST", path_template="/emails/drafts",
        is_action=True, body_fields=["invoice_id", "vendor_id", "subject", "body"],
    ),
}

MAX_RETRIES = 3
BACKOFF_BASE = 1.0


class ERPClient:
    def __init__(self, base_url: str, timeout: float = 15.0):
        self.base_url = base_url.rstrip("/")
        self.client = httpx.Client(base_url=self.base_url, timeout=timeout)

    def call_tool(
        self,
        tool_name: str,
        idem_key: str | None = None,
        **kwargs: Any,
    ) -> tuple[dict | None, int, str | None]:
        tool = TOOLS.get(tool_name)
        if not tool:
            return None, 0, f"Unknown tool: {tool_name}"

        for attempt in range(MAX_RETRIES):
            try:
                if tool.method == "GET":
                    path = tool.path_template.format(**kwargs)
                    resp = self.client.get(path)
                else:
                    headers = {}
                    if idem_key:
                        headers["Idempotency-Key"] = idem_key
                    body = {k: kwargs[k] for k in (tool.body_fields or []) if k in kwargs}
                    resp = self.client.post(tool.path_template, json=body, headers=headers)

                if resp.status_code in (503, 429):
                    retry_after = float(resp.headers.get("Retry-After", BACKOFF_BASE * (attempt + 1)))
                    time.sleep(retry_after)
                    continue

                if resp.status_code == 504:
                    time.sleep(BACKOFF_BASE * (attempt + 1))
                    continue

                if resp.status_code in (200, 201):
                    return resp.json(), resp.status_code, None

                return resp.json(), resp.status_code, resp.json().get("detail", "ERP error")

            except httpx.TimeoutException:
                if attempt < MAX_RETRIES - 1:
                    time.sleep(BACKOFF_BASE * (attempt + 1))
                    continue
                return None, 0, "ERP timeout after retries"

            except httpx.HTTPError as e:
                return None, 0, str(e)

        return None, 0, "ERP failed after retries"

    def close(self):
        self.client.close()
