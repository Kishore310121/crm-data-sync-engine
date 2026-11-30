"""Orchestrates a sync: plan (dry run) -> apply -> verify -> write back.

Safety rules:
1. Plan first. A plan is stored, and apply executes exactly the stored plan.
2. Optimistic concurrency. Before writing, each record is re-read; if someone changed it in
   the CRM after the plan was made, the item is marked CONFLICT and left alone.
3. Small batches (max 100), retried safely. Creates carry an idempotency key per batch.
4. Verify by re-reading. A write that returned 200 isn't trusted until the data is read back.
5. Nothing is ever deleted. CRM records missing from the sheet are only reported.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

import pandas as pd

from . import run_store as rs
from .crm_client import CRMClient, CRMError, chunked
from .logging_setup import get_logger
from .mapping import Mapping
from .planner import Action, build_plan, values_equal
from .run_store import RunStore, StoredItem
from .sources import SheetSource
from .validation import validate_rows

log = get_logger(__name__)


@dataclass
class RunSummary:
    run_id: str
    status: str
    plan_counts: dict
    result_counts: dict | None = None
    writeback: str | None = None


class SyncEngine:
    def __init__(self, client: CRMClient, store: RunStore, mapping: Mapping, batch_size: int = 100):
        self.client = client
        self.store = store
        self.mapping = mapping
        self.batch_size = batch_size

    # ------------------------------------------------------------ plan
    def plan(self, source: SheetSource, allow_create: bool = True) -> RunSummary:
        df = source.read()
        owners = self.client.list_active_users()
        validation = validate_rows(df, self.mapping, owners)
        crm_records = self.client.list_accounts()
        plan = build_plan(validation, crm_records, self.mapping, allow_create=allow_create)
        run_id = self.store.save_plan(plan, source.name, allow_create, getattr(source, "ref", source.name))
        self.store.log(run_id, "INFO", f"Read {len(df)} sheet rows and {len(crm_records)} CRM records; "
                                       f"{len(validation.issues)} validation issue(s)")
        log.info("Run %s planned: %s", run_id, plan.counts())
        return RunSummary(run_id, rs.PLANNED, plan.counts())

    # ------------------------------------------------------------ apply
    def apply(self, run_id: str, source: SheetSource | None = None) -> RunSummary:
        run = self.store.get_run(run_id)
        if run["status"] != rs.PLANNED:
            raise ValueError(f"Run {run_id} is {run['status']}; only a PLANNED run can be applied")
        self.store.set_run_status(run_id, rs.APPLYING)
        pending = self.store.items(run_id, status=rs.PENDING)
        self.store.log(run_id, "INFO", f"Applying {len(pending)} change(s) in batches of {self.batch_size}")

        try:
            pending = self._skip_conflicts(run_id, pending)
            self._apply_creates(run_id, [i for i in pending if i.action == Action.CREATE])
            self._apply_updates(run_id, [i for i in pending if i.action == Action.UPDATE])
            self._verify(run_id)
        except CRMError as exc:
            self.store.log(run_id, "ERROR", f"Run stopped: {exc}")
            self.store.set_run_status(run_id, rs.RUN_FAILED, self.store.item_status_counts(run_id))
            raise

        counts = self.store.item_status_counts(run_id)
        problems = counts.get(rs.FAILED, 0) + counts.get(rs.MISMATCH, 0) + counts.get(rs.CONFLICT, 0)
        status = rs.COMPLETED_WITH_ERRORS if problems else rs.COMPLETED
        self.store.set_run_status(run_id, status, counts)
        self.store.log(run_id, "INFO", f"Run finished {status}: {counts} "
                                       f"({self.client.request_count} API calls, {self.client.retry_count} retries)")
        writeback = self.write_back(run_id, source) if source is not None else None
        return RunSummary(run_id, status, run["plan_counts"], counts, writeback)

    def _skip_conflicts(self, run_id: str, items: list[StoredItem]) -> list[StoredItem]:
        """Drop items whose CRM state no longer matches what the plan saw."""
        key_field = self.mapping.key_field
        current_by_key: dict[str, list[dict]] = {}
        creates = [i for i in items if i.action == Action.CREATE]
        if creates:
            for rec in self.client.list_accounts():
                current_by_key.setdefault(str(rec.get(key_field, "")).upper(), []).append(rec)
        updates = [i for i in items if i.action == Action.UPDATE]
        current_by_id = {r["id"]: r for r in self.client.get_accounts([i.crm_id for i in updates])} if updates else {}

        keep, conflicts = [], []
        for item in items:
            if item.action == Action.CREATE and current_by_key.get(item.key):
                conflicts.append((item.row_number, rs.CONFLICT, current_by_key[item.key][0]["id"],
                                  "A CRM record with this key was created after the plan"))
            elif item.action == Action.UPDATE:
                current = current_by_id.get(item.crm_id)
                if current is None:
                    conflicts.append((item.row_number, rs.CONFLICT, None, "CRM record no longer exists"))
                    continue
                changed = [f for f, c in item.changes.items() if not values_equal(current.get(f), c["from"])]
                if changed:
                    conflicts.append((item.row_number, rs.CONFLICT, None,
                                      f"Changed in CRM since the plan: {', '.join(changed)}"))
                else:
                    keep.append(item)
            else:
                keep.append(item)
        if conflicts:
            self.store.update_items(run_id, conflicts)
            self.store.log(run_id, "WARNING", f"{len(conflicts)} item(s) skipped as conflicts")
        return keep

    def _apply_creates(self, run_id: str, items: list[StoredItem]) -> None:
        for n, batch in enumerate(chunked(items, self.batch_size), start=1):
            try:
                created = self.client.create_accounts([i.payload for i in batch], idempotency_key=f"{run_id}-create-{n}")
            except CRMError as exc:
                if exc.status and 400 <= exc.status < 500 and exc.status != 429:
                    self.store.update_items(run_id, [(i.row_number, rs.FAILED, None, str(exc)[:300]) for i in batch])
                    self.store.log(run_id, "ERROR", f"Create batch {n} rejected: {exc}")
                    continue
                raise
            ids = {c[self.mapping.key_field]: c["id"] for c in created}
            self.store.update_items(run_id, [
                (i.row_number, rs.APPLIED, ids.get(i.key), "Created") if i.key in ids
                else (i.row_number, rs.FAILED, None, "CRM did not confirm this record") for i in batch])
            self.store.log(run_id, "INFO", f"Create batch {n}: {len(created)}/{len(batch)} confirmed")

    def _apply_updates(self, run_id: str, items: list[StoredItem]) -> None:
        for n, batch in enumerate(chunked(items, self.batch_size), start=1):
            try:
                response = self.client.update_accounts([i.payload for i in batch])
            except CRMError as exc:
                if exc.status and 400 <= exc.status < 500 and exc.status != 429:
                    self.store.update_items(run_id, [(i.row_number, rs.FAILED, None, str(exc)[:300]) for i in batch])
                    self.store.log(run_id, "ERROR", f"Update batch {n} rejected: {exc}")
                    continue
                raise
            updated = set(response.get("updated", []))
            self.store.update_items(run_id, [
                (i.row_number, rs.APPLIED, None, f"Updated {', '.join(i.changes)}") if i.crm_id in updated
                else (i.row_number, rs.FAILED, None, "CRM did not confirm the update") for i in batch])
            self.store.log(run_id, "INFO", f"Update batch {n}: {len(updated)}/{len(batch)} confirmed")

    def _verify(self, run_id: str) -> None:
        applied = self.store.items(run_id, status=rs.APPLIED)
        if not applied:
            return
        current = {r["id"]: r for r in self.client.get_accounts([i.crm_id for i in applied if i.crm_id])}
        results = []
        for item in applied:
            record = current.get(item.crm_id)
            expected = {k: v for k, v in item.payload.items() if k != "id"}
            wrong = [f for f, v in expected.items() if record is None or not values_equal(record.get(f), v)]
            if wrong:
                results.append((item.row_number, rs.MISMATCH, None, f"Read-back differs: {', '.join(wrong)}"))
            else:
                results.append((item.row_number, rs.VERIFIED, None, item.result_message or "Verified"))
        self.store.update_items(run_id, results)
        verdicts = Counter(r[1] for r in results)
        self.store.log(run_id, "INFO" if not verdicts.get(rs.MISMATCH) else "WARNING",
                       f"Verification: {dict(verdicts)}")

    # ------------------------------------------------------------ results
    def results_frame(self, run_id: str) -> pd.DataFrame:
        run = self.store.get_run(run_id)
        stamp = run["finished_at"] or run["created_at"]
        rows = [{"row_number": i.row_number, "record_key": i.key, "sync_action": i.action.value,
                 "sync_status": i.status, "crm_id": i.crm_id or "",
                 "sync_message": i.result_message or i.plan_message, "synced_at": stamp,
                 "changes": "; ".join(f"{f}: {c['from']} -> {c['to']}" for f, c in i.changes.items())}
                for i in self.store.items(run_id)]
        return pd.DataFrame(rows)

    def write_back(self, run_id: str, source: SheetSource) -> str:
        target = source.write_results(self.results_frame(run_id))
        self.store.log(run_id, "INFO", f"Results written back to {target}")
        return target
