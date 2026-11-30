"""The engine's REST API, wired to an in-process mock CRM."""
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from crmsync.config import get_settings
from service.api import create_service
from tests.conftest import SAMPLE


@pytest.fixture
def api(engine, tmp_path):
    settings = replace(get_settings(), run_db_path=tmp_path / "runs.db", output_dir=tmp_path / "out")
    with TestClient(create_service(settings, lambda: engine)) as client:
        yield client


def upload(api, name="accounts_sheet.xlsx", **form):
    with open(SAMPLE / name, "rb") as fh:
        return api.post("/runs", files={"file": (name, fh.read())}, data=form)


def test_upload_plan_apply_report(api):
    created = upload(api)
    assert created.status_code == 201, created.text
    run = created.json()
    assert run["status"] == "PLANNED" and run["plan_counts"]["UPDATE"] == 30

    invalid = api.get(f"/runs/{run['run_id']}/items", params={"action": "invalid"}).json()["data"]
    assert len(invalid) == 7 and all(i["message"] for i in invalid)

    applied = api.post(f"/runs/{run['run_id']}/apply")
    assert applied.status_code == 200, applied.text
    assert applied.json()["result_counts"]["VERIFIED"] == 47
    assert applied.json()["written_back_to"].endswith(".synced.xlsx")

    assert api.post(f"/runs/{run['run_id']}/apply").status_code == 409
    report = api.get(f"/runs/{run['run_id']}/report")
    assert report.status_code == 200 and "VERIFIED" in report.text
    assert api.get(f"/runs/{run['run_id']}/results.csv").text.startswith("row_number")
    assert len(api.get(f"/runs/{run['run_id']}/missing-in-sheet").json()["data"]) > 0


def test_csv_upload_without_creates(api):
    run = upload(api, "accounts_sheet.csv", allow_create="false").json()
    assert run["plan_counts"]["CREATE"] == 0 and run["plan_counts"]["MISSING_IN_CRM"] == 17


def test_rejects_unknown_files_and_runs(api):
    assert api.post("/runs", files={"file": ("notes.txt", b"hello")}).status_code == 415
    assert api.get("/runs/nope").status_code == 404


def test_sheet_without_required_column_is_422(api, tmp_path):
    response = api.post("/runs", files={"file": ("bad.csv", b"Customer Ref,Account Name\nHX-10001,Apex\n")})
    assert response.status_code == 422 and "missing required column" in response.json()["detail"]
