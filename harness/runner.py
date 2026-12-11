"""CLI runner: processes a folder of invoices and writes decisions.

Supports parallel processing with WORKERS threads and resumable runs.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()

from harness.llm import LLMClient
from harness.loop import process_invoice
from harness.tools import ERPClient
from harness.tracing import Tracer

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
)
logger = logging.getLogger("harness")


class RateLimiter:
    """Limits calls per minute (for LLM rate limits)."""
    def __init__(self, max_per_minute: int):
        self.max_per_minute = max_per_minute
        self.lock = threading.Lock()
        self.timestamps: list[float] = []

    def acquire(self):
        if self.max_per_minute <= 0:
            return
        while True:
            with self.lock:
                now = time.time()
                self.timestamps = [t for t in self.timestamps if now - t < 60]
                if len(self.timestamps) < self.max_per_minute:
                    self.timestamps.append(now)
                    return
                wait = 60 - (now - self.timestamps[0]) + 0.1
            time.sleep(wait)


def _load_completed(out_file: Path) -> dict[str, dict]:
    completed = {}
    if out_file.exists():
        for line in out_file.read_text().splitlines():
            if line.strip():
                try:
                    d = json.loads(line)
                    completed[d["invoice_id"]] = d
                except (json.JSONDecodeError, KeyError):
                    continue
    return completed


def main():
    invoices_folder = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("INVOICES", "data/invoices/dev")
    out_path = sys.argv[2] if len(sys.argv) > 2 else os.environ.get("OUT", "out/decisions.jsonl")
    workers = int(os.environ.get("WORKERS", "4"))
    rate_limit = int(os.environ.get("LLM_RATE_LIMIT", "45"))

    invoices_dir = Path(invoices_folder)
    out_file = Path(out_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)

    invoice_files = sorted(invoices_dir.glob("INV-*.txt"))
    if not invoice_files:
        logger.error("No invoices found in %s", invoices_dir)
        sys.exit(1)

    completed = _load_completed(out_file)
    if completed:
        logger.info("Resuming: %d already completed, skipping them", len(completed))

    pending = [f for f in invoice_files if f.stem not in completed]
    if not pending:
        logger.info("All %d invoices already completed in %s", len(invoice_files), out_file)
        return

    run_id = f"run_{uuid.uuid4().hex[:8]}"
    logger.info("Run %s: %d invoices (%d pending) from %s -> %s (workers=%d)",
                run_id, len(invoice_files), len(pending), invoices_dir, out_file, workers)

    erp_url = os.environ.get("ERP_URL", "http://127.0.0.1:8100")
    rate = RateLimiter(rate_limit)
    tracer = Tracer(run_id)
    tracer.start_run(str(invoices_dir))

    write_lock = threading.Lock()
    already_processed: dict[str, dict] = {}
    ap_lock = threading.Lock()

    for inv_id, d in completed.items():
        already_processed[inv_id] = {
            "vendor_id": d.get("vendor_id"),
            "invoice_number": d.get("invoice_number"),
            "invoice_total": d.get("invoice_total"),
        }

    def _write_decision(decision: dict):
        with write_lock:
            with open(out_file, "a") as f:
                f.write(json.dumps(decision) + "\n")

    def _process_one(inv_file: Path) -> dict:
        invoice_id = inv_file.stem
        invoice_text = inv_file.read_text(encoding="utf-8", errors="replace")

        llm = LLMClient()
        erp = ERPClient(erp_url)
        t = Tracer(run_id)

        rate.acquire()

        try:
            with ap_lock:
                ap_snapshot = dict(already_processed)

            decision = process_invoice(
                invoice_id, invoice_text, run_id,
                llm, erp, t, ap_snapshot,
            )

            with ap_lock:
                already_processed[invoice_id] = {
                    "vendor_id": decision.get("vendor_id"),
                    "invoice_number": decision.get("invoice_number"),
                    "invoice_total": decision.get("invoice_total"),
                }

            t.save_decision(invoice_id, decision)
            _write_decision(decision)

            logger.info(
                "%s -> %s/%s (steps=%d tokens=%d cost=%.3f)",
                invoice_id, decision["decision"], decision["reason"],
                decision["steps"], decision["tokens"], decision["cost_inr"],
            )
            return decision
        finally:
            llm.close()
            erp.close()
            t.close()

    if workers <= 1:
        for inv_file in pending:
            _process_one(inv_file)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_process_one, f): f for f in pending}
            for future in as_completed(futures):
                inv_file = futures[future]
                try:
                    future.result()
                except Exception:
                    logger.exception("Failed %s", inv_file.stem)

    tracer.finish_run()
    tracer.close()

    total = len(completed) + len(pending)
    logger.info("Done. %d total decisions in %s", total, out_file)


if __name__ == "__main__":
    main()
