"""Command-line interface.

    python -m crmsync plan  --source data/sample/accounts_sheet.xlsx
    python -m crmsync apply <run_id> --source data/sample/accounts_sheet.xlsx
    python -m crmsync sync  --source data/sample/accounts_sheet.xlsx --apply
    python -m crmsync runs
    python -m crmsync report <run_id>
    python -m crmsync demo            # full walkthrough against an in-process mock CRM
"""
from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from .config import PROJECT_ROOT, Settings, get_settings
from .crm_client import CRMClient, CRMError
from .engine import RunSummary, SyncEngine
from .logging_setup import configure_logging, get_logger
from .mapping import load_mapping
from .reporting import write_csv, write_html
from .run_store import RunStore
from .sources import FileSource, GoogleSheetSource, SheetSource, source_from_ref
from .validation import SheetStructureError

log = get_logger("crmsync")


def build_engine(settings: Settings, client: CRMClient | None = None) -> SyncEngine:
    client = client or CRMClient.from_url(settings.crm_base_url, settings.crm_api_key, timeout=settings.http_timeout,
                                          max_retries=settings.max_retries, backoff_seconds=settings.backoff_seconds)
    return SyncEngine(client, RunStore(settings.run_db_path), load_mapping(settings.mapping_path), settings.batch_size)


def make_source(args, settings: Settings) -> SheetSource | None:
    if getattr(args, "gsheet", None):
        return GoogleSheetSource(args.gsheet, args.worksheet, settings.google_service_account_file)
    if getattr(args, "source", None):
        return FileSource(Path(args.source), settings.output_dir)
    return None


def write_reports(engine: SyncEngine, run_id: str, output_dir: Path) -> Path:
    run = engine.store.get_run(run_id)
    results = engine.results_frame(run_id)
    folder = output_dir / run_id
    write_csv(results, folder / "results.csv")
    return write_html(run, results, engine.store.events(run_id), folder / "report.html")


def print_summary(summary: RunSummary, report: Path) -> None:
    print(f"\nRun {summary.run_id}: {summary.status}")
    print("  Plan:    " + ", ".join(f"{k}={v}" for k, v in summary.plan_counts.items() if v))
    if summary.result_counts:
        print("  Result:  " + ", ".join(f"{k}={v}" for k, v in summary.result_counts.items() if v))
    if summary.writeback:
        print(f"  Results written back to: {summary.writeback}")
    print(f"  Report:  {report}")


def add_source_args(p: argparse.ArgumentParser, required: bool) -> None:
    group = p.add_mutually_exclusive_group(required=required)
    group.add_argument("--source", help="path to a .csv or .xlsx sheet")
    group.add_argument("--gsheet", help="Google Sheets spreadsheet id (needs GOOGLE_SERVICE_ACCOUNT_FILE)")
    p.add_argument("--worksheet", default="Accounts", help="worksheet name for --gsheet")


def run_demo(settings: Settings) -> int:
    """Fresh mock CRM in-process, a dry run, then an apply with rate limits and failures switched on."""
    import warnings

    warnings.filterwarnings("ignore", category=DeprecationWarning)
    from fastapi.testclient import TestClient

    from mock_crm.app import create_app

    workdir = Path(tempfile.mkdtemp(prefix="crmsync-demo-"))
    api_key = "demo-key"
    app = create_app(workdir / "mock_crm.db", api_key, seed_dir=PROJECT_ROOT / "data" / "sample", random_seed=1)
    http = TestClient(app)
    client = CRMClient(http, api_key, max_retries=6, backoff_seconds=0.05)
    demo_settings = Settings(**{**settings.__dict__, "run_db_path": workdir / "sync_runs.db",
                                "output_dir": PROJECT_ROOT / "output" / "demo"})
    engine = build_engine(demo_settings, client)
    source = FileSource(PROJECT_ROOT / "data" / "sample" / "accounts_sheet.xlsx", demo_settings.output_dir)

    print("1) Dry run (nothing is written)")
    plan = engine.plan(source)
    print_summary(plan, write_reports(engine, plan.run_id, demo_settings.output_dir))

    print("\n2) Switching on CRM faults: 8 calls/s limit, next 2 calls fail with 503, "
          "first create's response is lost after commit")
    http.put("/admin/faults", headers={"X-API-Key": api_key},
             json={"rate_limit_per_second": 8, "fail_next": 2, "lose_next_create_responses": 1})

    print("\n3) Apply the reviewed plan, verify by re-reading, write results back to a copy of the sheet")
    result = engine.apply(plan.run_id, source)
    print_summary(result, write_reports(engine, plan.run_id, demo_settings.output_dir))
    print(f"  API calls: {client.request_count}, retries: {client.retry_count}")

    print("\n4) Same sheet again: everything should now be NO_CHANGE (idempotent sync)")
    http.put("/admin/faults", headers={"X-API-Key": api_key}, json={})
    again = engine.plan(source)
    print_summary(again, write_reports(engine, again.run_id, demo_settings.output_dir))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="crmsync", description="Spreadsheet to CRM synchronisation")
    sub = parser.add_subparsers(dest="command", required=True)
    p_plan = sub.add_parser("plan", help="dry run: validate, match and store a plan")
    add_source_args(p_plan, required=True)
    p_plan.add_argument("--no-create", action="store_true", help="report unknown keys instead of creating them")
    p_apply = sub.add_parser("apply", help="apply a stored plan")
    p_apply.add_argument("run_id")
    add_source_args(p_apply, required=False)
    p_sync = sub.add_parser("sync", help="plan and (optionally) apply in one step")
    add_source_args(p_sync, required=True)
    p_sync.add_argument("--apply", action="store_true")
    p_sync.add_argument("--no-create", action="store_true")
    sub.add_parser("runs", help="list recent runs")
    p_report = sub.add_parser("report", help="write the HTML/CSV report for a run")
    p_report.add_argument("run_id")
    sub.add_parser("demo", help="end-to-end demo against an in-process mock CRM")
    args = parser.parse_args(argv)

    settings = get_settings()
    configure_logging(settings.log_level)
    try:
        if args.command == "demo":
            return run_demo(settings)
        engine = build_engine(settings)
        if args.command == "runs":
            for run in engine.store.list_runs():
                print(f"{run['run_id']}  {run['status']:<22} {run['source']}  plan={run['plan_counts']}")
            return 0
        if args.command == "report":
            print(write_reports(engine, args.run_id, settings.output_dir))
            return 0
        source = make_source(args, settings)
        if args.command == "apply":
            if source is None:  # write back to the sheet the plan was made from
                ref = engine.store.get_run(args.run_id)["source_ref"]
                source = source_from_ref(ref, settings.output_dir, settings.google_service_account_file)
            summary = engine.apply(args.run_id, source)
        else:
            summary = engine.plan(source, allow_create=not args.no_create)
            if args.command == "sync" and args.apply:
                summary = engine.apply(summary.run_id, source)
        print_summary(summary, write_reports(engine, summary.run_id, settings.output_dir))
        return 0
    except (SheetStructureError, FileNotFoundError, KeyError, ValueError, CRMError) as exc:
        log.error("%s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
