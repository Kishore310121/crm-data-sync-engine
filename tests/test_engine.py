"""End-to-end: engine + mock CRM (in-process) using the committed sample sheet."""
import pandas as pd
import pytest

from crmsync import run_store as rs
from crmsync.sources import RESULT_COLUMNS, GoogleSheetSource
from tests.conftest import API_KEY, set_faults

EXPECTED_PLAN = {"CREATE": 17, "UPDATE": 30, "NO_CHANGE": 54, "INVALID": 7, "DUPLICATE_IN_SHEET": 4,
                 "AMBIGUOUS_MATCH": 1, "MISSING_IN_CRM": 0}


def accounts_with_ref(crm_http, ref):
    body = crm_http.get("/api/v1/accounts", params={"external_ref": ref}, headers={"X-API-Key": API_KEY}).json()
    return body["data"]


def test_plan_on_sample_sheet(engine, sheet):
    summary = engine.plan(sheet)
    counts = {k: v for k, v in summary.plan_counts.items() if k != "NOT_IN_SHEET"}
    assert counts == EXPECTED_PLAN
    items = {i.key: i for i in engine.store.items(summary.run_id)}
    assert items["HX-10150"].action.value == "AMBIGUOUS_MATCH"  # duplicated key already in the CRM


def test_apply_survives_faults_without_duplicates(engine, sheet, crm_http, sleeps):
    run_id = engine.plan(sheet).run_id
    set_faults(crm_http, fail_next=3, lose_next_create_responses=1)
    summary = engine.apply(run_id, sheet)

    assert summary.status == rs.COMPLETED
    assert summary.result_counts == {rs.VERIFIED: 47, rs.SKIPPED: 66}
    assert len(sleeps) >= 4  # 3 x 503 + the lost create response
    for i in range(17):  # every new account exists exactly once despite the retried create
        assert len(accounts_with_ref(crm_http, f"HX-{10301 + i}")) <= 1
    created = [i for i in engine.store.items(run_id) if i.action.value == "CREATE"]
    assert all(i.status == rs.VERIFIED and i.crm_id for i in created)

    again = engine.plan(sheet)
    assert again.plan_counts["CREATE"] == 0 and again.plan_counts["UPDATE"] == 0
    assert again.plan_counts["NO_CHANGE"] == 101


def test_conflicting_edit_in_crm_is_not_overwritten(engine, sheet, crm_http):
    run_id = engine.plan(sheet).run_id
    target = next(i for i in engine.store.items(run_id) if i.action.value == "UPDATE" and "status" in i.changes)
    planned = target.changes["status"]
    someone_elses = next(s for s in ("Prospect", "Customer", "Churned") if s not in (planned["from"], planned["to"]))
    crm_http.patch("/api/v1/accounts/bulk-update", headers={"X-API-Key": API_KEY},
                   json={"records": [{"id": target.crm_id, "status": someone_elses}]})  # edited after the plan

    summary = engine.apply(run_id)
    item = next(i for i in engine.store.items(run_id) if i.row_number == target.row_number)
    assert item.status == rs.CONFLICT and "status" in item.result_message
    current = crm_http.post("/api/v1/accounts/find", headers={"X-API-Key": API_KEY},
                            json={"ids": [target.crm_id]}).json()["data"][0]
    assert current["status"] == someone_elses  # the other person's edit survives
    assert summary.status == rs.COMPLETED_WITH_ERRORS


def test_run_can_only_be_applied_once(engine, sheet):
    run_id = engine.plan(sheet).run_id
    engine.apply(run_id)
    with pytest.raises(ValueError, match="only a PLANNED run"):
        engine.apply(run_id)


def test_outage_marks_run_failed(engine, sheet, crm_http):
    run_id = engine.plan(sheet).run_id
    set_faults(crm_http, fail_rate=1.0)
    with pytest.raises(Exception):
        engine.apply(run_id)
    assert engine.store.get_run(run_id)["status"] == rs.RUN_FAILED


def test_write_back_appends_columns_and_keeps_order(engine, sheet, tmp_path):
    original = sheet.read()
    summary = engine.apply(engine.plan(sheet).run_id, sheet)
    out = pd.read_excel(summary.writeback, dtype=object)
    assert list(out.columns) == list(original.columns) + RESULT_COLUMNS
    assert out["Notes (sales team)"].fillna("").tolist() == original["Notes (sales team)"].tolist()
    assert set(out["sync_status"].dropna()) <= {rs.VERIFIED, rs.SKIPPED}


class FakeWorksheet:
    def __init__(self, values):
        self.values = [list(r) for r in values]
        self.updates = []

    def get_all_values(self):
        return [list(r) for r in self.values]

    def batch_update(self, updates):
        self.updates.extend(updates)
        for u in updates:
            col = u["range"].split(":")[0].rstrip("0123456789")
            index = sum((ord(ch) - 64) * 26 ** p for p, ch in enumerate(reversed(col))) - 1
            for r, (value,) in enumerate(u["values"]):
                row = self.values[r] if r < len(self.values) else self.values.append([]) or self.values[r]
                row.extend([""] * (index + 1 - len(row)))
                row[index] = value


def test_google_sheet_write_back_touches_only_result_columns():
    ws = FakeWorksheet([["Ref", "Name", "Notes"], ["HX-1", "Apex", "keep me"], ["HX-2", "Zen", ""]])
    source = GoogleSheetSource("sheet-id", "Accounts", worksheet=ws)
    results = pd.DataFrame([{"row_number": 2, "sync_action": "UPDATE", "sync_status": "VERIFIED", "crm_id": "acc_1",
                             "sync_message": "ok", "synced_at": "t"}])
    source.write_results(results)
    assert [u["range"] for u in ws.updates] == ["D1:D3", "E1:E3", "F1:F3", "G1:G3", "H1:H3"]
    assert ws.values[1][:3] == ["HX-1", "Apex", "keep me"] and ws.values[1][3:5] == ["UPDATE", "VERIFIED"]
    ws.updates.clear()
    source.write_results(results)  # second run refreshes the same columns, never adds new ones
    assert [u["range"] for u in ws.updates] == ["D1:D3", "E1:E3", "F1:F3", "G1:G3", "H1:H3"]
