"""Tracing: store every model call and tool call in PostgreSQL."""
from __future__ import annotations

import json
import os
import time
from typing import Any


def get_db_url() -> str:
    return os.environ.get("DATABASE_URL", "postgresql://zenp2p:zenp2p@localhost:5432/zenp2p")


def get_connection():
    import psycopg2
    return psycopg2.connect(get_db_url())


MIGRATION_SQL = """
CREATE TABLE IF NOT EXISTS trace_runs (
    run_id TEXT PRIMARY KEY,
    started_at DOUBLE PRECISION NOT NULL,
    finished_at DOUBLE PRECISION,
    invoices_folder TEXT,
    status TEXT DEFAULT 'running'
);

CREATE TABLE IF NOT EXISTS trace_steps (
    id SERIAL PRIMARY KEY,
    run_id TEXT NOT NULL,
    invoice_id TEXT NOT NULL,
    step_number INTEGER NOT NULL,
    step_type TEXT NOT NULL,
    request TEXT,
    response TEXT,
    tokens_in INTEGER DEFAULT 0,
    tokens_out INTEGER DEFAULT 0,
    cost_inr DOUBLE PRECISION DEFAULT 0,
    duration_ms DOUBLE PRECISION DEFAULT 0,
    error TEXT,
    created_at DOUBLE PRECISION NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_trace_steps_run ON trace_steps(run_id);
CREATE INDEX IF NOT EXISTS idx_trace_steps_invoice ON trace_steps(run_id, invoice_id);

CREATE TABLE IF NOT EXISTS trace_decisions (
    run_id TEXT NOT NULL,
    invoice_id TEXT NOT NULL,
    decision_json TEXT NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (run_id, invoice_id)
);
"""


def migrate():
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(MIGRATION_SQL)
        conn.commit()
    finally:
        conn.close()


class Tracer:
    def __init__(self, run_id: str, conn=None):
        self.run_id = run_id
        self._conn = conn

    @property
    def conn(self):
        if self._conn is None or self._conn.closed:
            self._conn = get_connection()
        return self._conn

    def start_run(self, invoices_folder: str):
        with self.conn.cursor() as cur:
            cur.execute(
                "INSERT INTO trace_runs (run_id, started_at, invoices_folder) VALUES (%s, %s, %s) "
                "ON CONFLICT (run_id) DO NOTHING",
                (self.run_id, time.time(), invoices_folder),
            )
        self.conn.commit()

    def log_step(
        self,
        invoice_id: str,
        step_number: int,
        step_type: str,
        request: Any = None,
        response: Any = None,
        tokens_in: int = 0,
        tokens_out: int = 0,
        cost_inr: float = 0.0,
        duration_ms: float = 0.0,
        error: str | None = None,
    ):
        req_str = json.dumps(request, default=str) if request is not None else None
        resp_str = json.dumps(response, default=str) if response is not None else None
        with self.conn.cursor() as cur:
            cur.execute(
                "INSERT INTO trace_steps "
                "(run_id, invoice_id, step_number, step_type, request, response, "
                "tokens_in, tokens_out, cost_inr, duration_ms, error, created_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (self.run_id, invoice_id, step_number, step_type,
                 req_str, resp_str, tokens_in, tokens_out, cost_inr,
                 duration_ms, error, time.time()),
            )
        self.conn.commit()

    def save_decision(self, invoice_id: str, decision: dict):
        with self.conn.cursor() as cur:
            cur.execute(
                "INSERT INTO trace_decisions (run_id, invoice_id, decision_json, created_at) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT (run_id, invoice_id) DO UPDATE SET decision_json = EXCLUDED.decision_json",
                (self.run_id, invoice_id, json.dumps(decision), time.time()),
            )
        self.conn.commit()

    def finish_run(self):
        with self.conn.cursor() as cur:
            cur.execute(
                "UPDATE trace_runs SET finished_at = %s, status = 'completed' WHERE run_id = %s",
                (time.time(), self.run_id),
            )
        self.conn.commit()

    def get_steps(self, invoice_id: str) -> list[dict]:
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT step_number, step_type, request, response, tokens_in, tokens_out, "
                "cost_inr, duration_ms, error FROM trace_steps "
                "WHERE run_id = %s AND invoice_id = %s ORDER BY step_number",
                (self.run_id, invoice_id),
            )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]

    def get_decision(self, invoice_id: str) -> dict | None:
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT decision_json FROM trace_decisions WHERE run_id = %s AND invoice_id = %s",
                (self.run_id, invoice_id),
            )
            row = cur.fetchone()
            return json.loads(row[0]) if row else None

    def close(self):
        if self._conn and not self._conn.closed:
            self._conn.close()
