"""SQLite store for sync runs, their per-row items and an execution log."""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from .planner import Action, Plan

SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_runs (
    run_id        TEXT PRIMARY KEY,
    created_at    TEXT NOT NULL,
    finished_at   TEXT,
    source        TEXT NOT NULL,
    source_ref    TEXT NOT NULL,
    allow_create  INTEGER NOT NULL,
    status        TEXT NOT NULL,
    plan_counts   TEXT NOT NULL,
    result_counts TEXT,
    missing_json  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sync_items (
    run_id        TEXT NOT NULL REFERENCES sync_runs(run_id),
    row_number    INTEGER NOT NULL,
    record_key    TEXT,
    action        TEXT NOT NULL,
    crm_id        TEXT,
    changes_json  TEXT NOT NULL,
    payload_json  TEXT NOT NULL,
    plan_message  TEXT,
    status        TEXT NOT NULL,
    result_message TEXT,
    PRIMARY KEY (run_id, row_number)
);
CREATE TABLE IF NOT EXISTS sync_events (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id   TEXT NOT NULL,
    ts       TEXT NOT NULL,
    level    TEXT NOT NULL,
    message  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_items_status ON sync_items(run_id, status);
"""

# item statuses
PENDING, SKIPPED, APPLIED, FAILED, CONFLICT, VERIFIED, MISMATCH = (
    "PENDING", "SKIPPED", "APPLIED", "FAILED", "CONFLICT", "VERIFIED", "MISMATCH")
# run statuses
PLANNED, APPLYING, COMPLETED, COMPLETED_WITH_ERRORS, RUN_FAILED = (
    "PLANNED", "APPLYING", "COMPLETED", "COMPLETED_WITH_ERRORS", "FAILED")


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass
class StoredItem:
    row_number: int
    key: str
    action: Action
    crm_id: str | None
    changes: dict
    payload: dict
    plan_message: str
    status: str
    result_message: str | None


class RunStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ------------------------------------------------------------ runs
    def save_plan(self, plan: Plan, source: str, allow_create: bool, source_ref: str = "") -> str:
        run_id = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO sync_runs(run_id, created_at, source, source_ref, allow_create, status, plan_counts, missing_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, now_iso(), source, source_ref or source, int(allow_create), PLANNED, json.dumps(plan.counts()),
                 json.dumps(plan.missing_in_sheet)))
            conn.executemany(
                "INSERT INTO sync_items VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(run_id, i.row_number, i.key, i.action.value, i.crm_id, json.dumps(i.changes, default=str),
                  json.dumps(i.payload, default=str), i.message, PENDING if i.action.writes else SKIPPED, None)
                 for i in plan.items])
        self.log(run_id, "INFO", f"Plan saved from {source}: {plan.counts()}")
        return run_id

    def get_run(self, run_id: str) -> dict:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM sync_runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(f"Run {run_id} not found")
        run = dict(row)
        run["plan_counts"] = json.loads(run["plan_counts"])
        run["result_counts"] = json.loads(run["result_counts"]) if run["result_counts"] else None
        run["missing_in_sheet"] = json.loads(run.pop("missing_json"))
        run["allow_create"] = bool(run["allow_create"])
        return run

    def list_runs(self, limit: int = 20) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute("SELECT run_id, created_at, finished_at, source, status, plan_counts, result_counts "
                                "FROM sync_runs ORDER BY created_at DESC, run_id DESC LIMIT ?", (limit,)).fetchall()
        return [{**dict(r), "plan_counts": json.loads(r["plan_counts"]),
                 "result_counts": json.loads(r["result_counts"]) if r["result_counts"] else None} for r in rows]

    def set_run_status(self, run_id: str, status: str, result_counts: dict | None = None) -> None:
        finished = now_iso() if status in (COMPLETED, COMPLETED_WITH_ERRORS, RUN_FAILED) else None
        with self._conn() as conn:
            conn.execute("UPDATE sync_runs SET status = ?, result_counts = COALESCE(?, result_counts), "
                         "finished_at = COALESCE(?, finished_at) WHERE run_id = ?",
                         (status, json.dumps(result_counts) if result_counts else None, finished, run_id))

    # ------------------------------------------------------------ items
    def items(self, run_id: str, status: str | None = None) -> list[StoredItem]:
        sql = "SELECT * FROM sync_items WHERE run_id = ?" + (" AND status = ?" if status else "") + " ORDER BY row_number"
        with self._conn() as conn:
            rows = conn.execute(sql, (run_id, status) if status else (run_id,)).fetchall()
        return [StoredItem(r["row_number"], r["record_key"], Action(r["action"]), r["crm_id"],
                           json.loads(r["changes_json"]), json.loads(r["payload_json"]), r["plan_message"],
                           r["status"], r["result_message"]) for r in rows]

    def update_items(self, run_id: str, updates: list[tuple[int, str, str | None, str]]) -> None:
        """updates: (row_number, status, crm_id or None to keep, message)"""
        with self._conn() as conn:
            conn.executemany(
                "UPDATE sync_items SET status = ?, crm_id = COALESCE(?, crm_id), result_message = ? "
                "WHERE run_id = ? AND row_number = ?",
                [(status, crm_id, message, run_id, row) for row, status, crm_id, message in updates])

    def item_status_counts(self, run_id: str) -> dict[str, int]:
        with self._conn() as conn:
            rows = conn.execute("SELECT status, COUNT(*) AS n FROM sync_items WHERE run_id = ? GROUP BY status",
                                (run_id,)).fetchall()
        return {r["status"]: r["n"] for r in rows}

    # ------------------------------------------------------------ events
    def log(self, run_id: str, level: str, message: str) -> None:
        with self._conn() as conn:
            conn.execute("INSERT INTO sync_events(run_id, ts, level, message) VALUES (?, ?, ?, ?)",
                         (run_id, now_iso(), level, message))

    def events(self, run_id: str) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute("SELECT ts, level, message FROM sync_events WHERE run_id = ? ORDER BY id",
                                (run_id,)).fetchall()
        return [dict(r) for r in rows]
