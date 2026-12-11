"""Replay: re-run an invoice from its trace, no model or ERP calls."""
from __future__ import annotations

import json
import os
import sys

from dotenv import load_dotenv
load_dotenv()

from harness.tracing import Tracer


def main():
    run_id = None
    invoice_id = None

    for arg in sys.argv[1:]:
        if arg.startswith("--run="):
            run_id = arg.split("=", 1)[1]
        elif arg.startswith("--invoice="):
            invoice_id = arg.split("=", 1)[1]

    if not run_id:
        run_id = os.environ.get("RUN")
    if not invoice_id:
        invoice_id = os.environ.get("INVOICE")

    if not run_id or not invoice_id:
        print("Usage: python -m harness.replay --run=RUN_ID --invoice=INVOICE_ID", file=sys.stderr)
        sys.exit(1)

    tracer = Tracer(run_id)

    decision = tracer.get_decision(invoice_id)
    if not decision:
        print(f"No decision found for run={run_id} invoice={invoice_id}", file=sys.stderr)
        tracer.close()
        sys.exit(1)

    print(json.dumps(decision))
    print(json.dumps({"model_calls": 0, "erp_calls": 0}))
    tracer.close()


if __name__ == "__main__":
    main()
