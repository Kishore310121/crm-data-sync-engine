"""Where sheet data comes from, and where sync results are written back.

Write-back rule: result columns are **appended to the right** of the existing columns (or
refreshed in place if a previous run already added them). Existing columns are never
reordered, renamed or overwritten, because people and formulas depend on their position.
"""
from __future__ import annotations

from pathlib import Path
from typing import Protocol

import pandas as pd

from .logging_setup import get_logger

log = get_logger(__name__)

RESULT_COLUMNS = ["sync_action", "sync_status", "crm_id", "sync_message", "synced_at"]


class SheetSource(Protocol):
    name: str

    def read(self) -> pd.DataFrame: ...

    def write_results(self, results: pd.DataFrame) -> str:
        """results: one row per sheet row_number with RESULT_COLUMNS. Returns where it was written."""
        ...


def merge_result_columns(header: list[str], rows: list[list], results: pd.DataFrame,
                         header_rows: int = 1) -> tuple[list[str], list[list]]:
    """Return a new header and rows with result columns appended (or refreshed in place)."""
    header = list(header)
    positions = {}
    for col in RESULT_COLUMNS:
        if col not in header:
            header.append(col)
        positions[col] = header.index(col)
    width = len(header)
    by_row = results.set_index("row_number") if not results.empty else pd.DataFrame()
    out_rows = []
    for i, row in enumerate(rows):
        row = list(row) + [""] * (width - len(row))
        sheet_row = i + 1 + header_rows
        if sheet_row in by_row.index:
            for col in RESULT_COLUMNS:
                value = by_row.at[sheet_row, col]
                row[positions[col]] = "" if pd.isna(value) else str(value)
        out_rows.append(row)
    return header, out_rows


class FileSource:
    """CSV or Excel file. Results go to a new file in the output folder; the input is untouched."""

    def __init__(self, path: Path, output_dir: Path, sheet_name: str | int = 0):
        if not path.exists():
            raise FileNotFoundError(f"Sheet not found: {path}")
        if path.suffix.lower() not in (".csv", ".xlsx"):
            raise ValueError("Only .csv and .xlsx files are supported")
        self.path = path
        self.output_dir = output_dir
        self.sheet_name = sheet_name
        self.name = path.name
        self.ref = f"file:{path.resolve()}"

    def read(self) -> pd.DataFrame:
        if self.path.suffix.lower() == ".csv":
            return pd.read_csv(self.path, dtype=str, keep_default_na=False)
        return pd.read_excel(self.path, sheet_name=self.sheet_name, dtype=object).fillna("")

    def write_results(self, results: pd.DataFrame) -> str:
        df = self.read()
        header, rows = merge_result_columns([str(c) for c in df.columns], df.values.tolist(), results)
        out = pd.DataFrame(rows, columns=header)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        target = self.output_dir / f"{self.path.stem}.synced{self.path.suffix}"
        if target.suffix == ".csv":
            out.to_csv(target, index=False)
        else:
            out.to_excel(target, index=False)
        log.info("Wrote sync results to %s", target)
        return str(target)


class GoogleSheetSource:
    """A worksheet in Google Sheets, read and written through a service account (gspread).

    Share the spreadsheet with the service account's e-mail address, then set
    GOOGLE_SERVICE_ACCOUNT_FILE to its JSON key. `worksheet` can be injected for testing.
    """

    def __init__(self, spreadsheet_id: str, worksheet_name: str, service_account_file: str = "", worksheet=None):
        self.name = f"gsheet:{spreadsheet_id}/{worksheet_name}"
        self.ref = self.name
        if worksheet is None:
            if not service_account_file:
                raise ValueError("Set GOOGLE_SERVICE_ACCOUNT_FILE to use a Google Sheet source")
            import gspread  # imported lazily so file-based syncs don't need Google credentials

            client = gspread.service_account(filename=service_account_file)
            worksheet = client.open_by_key(spreadsheet_id).worksheet(worksheet_name)
        self.worksheet = worksheet

    def read(self) -> pd.DataFrame:
        values = self.worksheet.get_all_values()
        if not values:
            return pd.DataFrame()
        header, rows = values[0], values[1:]
        width = len(header)
        return pd.DataFrame([r + [""] * (width - len(r)) for r in rows], columns=header)

    def write_results(self, results: pd.DataFrame) -> str:
        from gspread.utils import rowcol_to_a1

        values = self.worksheet.get_all_values()
        header, rows = merge_result_columns(values[0], values[1:], results)
        # one range per result column, so no other cell (or formula) is ever rewritten
        updates = []
        for col in RESULT_COLUMNS:
            index = header.index(col) + 1
            column_values = [[col]] + [[r[index - 1]] for r in rows]
            updates.append({"range": f"{rowcol_to_a1(1, index)}:{rowcol_to_a1(len(column_values), index)}",
                            "values": column_values})
        self.worksheet.batch_update(updates)
        ranges = ", ".join(u["range"] for u in updates)
        log.info("Wrote sync results to %s (%s)", self.name, ranges)
        return f"{self.name} ({ranges})"


def source_from_ref(ref: str, output_dir: Path, service_account_file: str = "") -> SheetSource:
    """Re-open the sheet a run was planned from (used to write results back after apply)."""
    if ref.startswith("file:"):
        return FileSource(Path(ref[5:]), output_dir)
    if ref.startswith("gsheet:"):
        spreadsheet_id, _, worksheet = ref[7:].partition("/")
        return GoogleSheetSource(spreadsheet_id, worksheet, service_account_file)
    raise ValueError(f"Unknown source reference {ref!r}")
