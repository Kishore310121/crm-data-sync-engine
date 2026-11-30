"""REST API for the sync engine: upload a sheet, review the plan, apply it, read the results.

Run:  uvicorn service.api:default_app --factory --port 8800   (docs at /docs)
"""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel

from crmsync.config import Settings, get_settings
from crmsync.crm_client import CRMError
from crmsync.engine import SyncEngine
from crmsync.reporting import render_html
from crmsync.sources import FileSource, GoogleSheetSource, source_from_ref
from crmsync.validation import SheetStructureError

MAX_UPLOAD_BYTES = 5 * 1024 * 1024


class GoogleSheetRequest(BaseModel):
    spreadsheet_id: str
    worksheet: str = "Accounts"
    allow_create: bool = True


def _summary(engine: SyncEngine, run_id: str) -> dict:
    run = engine.store.get_run(run_id)
    return {
        "run_id": run_id, "status": run["status"], "source": run["source"], "created_at": run["created_at"],
        "finished_at": run["finished_at"], "allow_create": run["allow_create"],
        "plan_counts": run["plan_counts"], "result_counts": run["result_counts"],
        "links": {"items": f"/runs/{run_id}/items", "events": f"/runs/{run_id}/events",
                  "report": f"/runs/{run_id}/report", "results_csv": f"/runs/{run_id}/results.csv",
                  "apply": f"/runs/{run_id}/apply"},
    }


def create_service(settings: Settings, engine_factory: Callable[[], SyncEngine]) -> FastAPI:
    app = FastAPI(title="CRM Data Sync Engine", version="1.0.0",
                  description="Validate a spreadsheet against a CRM, review the planned changes, then apply them "
                              "with retries, conflict checks and read-back verification.")
    uploads = settings.run_db_path.parent / "uploads"
    engine = engine_factory()

    def run_or_404(run_id: str) -> dict:
        try:
            return engine.store.get_run(run_id)
        except KeyError:
            raise HTTPException(404, f"Run {run_id} not found") from None

    def plan_from(source, allow_create: bool) -> dict:
        try:
            summary = engine.plan(source, allow_create=allow_create)
        except SheetStructureError as exc:
            raise HTTPException(422, str(exc)) from None
        except CRMError as exc:
            raise HTTPException(502, f"CRM unavailable: {exc}") from None
        return _summary(engine, summary.run_id)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/runs", status_code=201, summary="Upload a .csv/.xlsx sheet and create a plan (dry run)")
    async def create_run(file: UploadFile = File(...), allow_create: bool = Form(True)):
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in (".csv", ".xlsx"):
            raise HTTPException(415, "Upload a .csv or .xlsx file")
        content = await file.read()
        if len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "File is larger than 5 MB")
        uploads.mkdir(parents=True, exist_ok=True)
        safe_name = Path(file.filename).name.replace(" ", "_")
        path = uploads / f"{uuid.uuid4().hex[:8]}_{safe_name}"
        path.write_bytes(content)
        return plan_from(FileSource(path, settings.output_dir), allow_create)

    @app.post("/runs/google-sheet", status_code=201, summary="Create a plan from a Google Sheet")
    def create_run_from_gsheet(body: GoogleSheetRequest):
        try:
            source = GoogleSheetSource(body.spreadsheet_id, body.worksheet, settings.google_service_account_file)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return plan_from(source, body.allow_create)

    @app.get("/runs", summary="Recent runs")
    def list_runs(limit: int = 20):
        return {"data": engine.store.list_runs(limit)}

    @app.get("/runs/{run_id}")
    def get_run(run_id: str):
        run_or_404(run_id)
        return _summary(engine, run_id)

    @app.get("/runs/{run_id}/items", summary="Per-row plan and results, filterable")
    def get_items(run_id: str, action: str | None = None, status: str | None = None):
        run_or_404(run_id)
        items = engine.store.items(run_id, status=status)
        if action:
            items = [i for i in items if i.action.value == action.upper()]
        return {"data": [{"row_number": i.row_number, "key": i.key, "action": i.action.value, "status": i.status,
                          "crm_id": i.crm_id, "changes": i.changes, "message": i.result_message or i.plan_message}
                         for i in items]}

    @app.get("/runs/{run_id}/missing-in-sheet", summary="CRM records not present in the sheet (never deleted)")
    def missing(run_id: str):
        return {"data": run_or_404(run_id)["missing_in_sheet"]}

    @app.get("/runs/{run_id}/events", summary="Execution log")
    def get_events(run_id: str):
        run_or_404(run_id)
        return {"data": engine.store.events(run_id)}

    @app.post("/runs/{run_id}/apply", summary="Apply a reviewed plan and write results back to the sheet")
    def apply_run(run_id: str, write_back: bool = True):
        run = run_or_404(run_id)
        if run["status"] != "PLANNED":
            raise HTTPException(409, f"Run is {run['status']}; only a PLANNED run can be applied")
        source = source_from_ref(run["source_ref"], settings.output_dir,
                                 settings.google_service_account_file) if write_back else None
        try:
            summary = engine.apply(run_id, source)
        except CRMError as exc:
            raise HTTPException(502, f"Run stopped, CRM unavailable: {exc}") from None
        return {**_summary(engine, run_id), "written_back_to": summary.writeback}

    @app.get("/runs/{run_id}/report", response_class=HTMLResponse, summary="HTML report")
    def report(run_id: str):
        run = run_or_404(run_id)
        return render_html(run, engine.results_frame(run_id), engine.store.events(run_id))

    @app.get("/runs/{run_id}/results.csv", response_class=PlainTextResponse, summary="Results as CSV")
    def results_csv(run_id: str):
        run_or_404(run_id)
        return PlainTextResponse(engine.results_frame(run_id).to_csv(index=False), media_type="text/csv")

    return app


def default_app() -> FastAPI:
    """App factory for uvicorn --factory."""
    from crmsync.cli import build_engine
    from crmsync.logging_setup import configure_logging

    settings = get_settings()
    configure_logging(settings.log_level)
    return create_service(settings, lambda: build_engine(settings))
