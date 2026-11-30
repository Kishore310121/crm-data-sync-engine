"""Validate and normalise sheet rows against the mapping.

A row with any problem is rejected as a whole (never half-synced), and every problem in the
row is reported, so the sheet owner can fix everything in one pass.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from . import normalize
from .mapping import FieldSpec, Mapping

HEADER_ROWS = 1  # sheet row numbers shown to users are 1-based and include the header


@dataclass
class SheetRecord:
    row_number: int
    key: str
    values: dict[str, object]


@dataclass
class RowIssue:
    row_number: int
    key: str
    column: str
    message: str


@dataclass
class ValidationResult:
    records: list[SheetRecord] = field(default_factory=list)
    issues: list[RowIssue] = field(default_factory=list)

    @property
    def invalid_rows(self) -> set[int]:
        return {i.row_number for i in self.issues}


class SheetStructureError(ValueError):
    """The sheet itself is unusable (e.g. a required column is missing)."""


def check_columns(df: pd.DataFrame, mapping: Mapping) -> None:
    present = {str(c).strip() for c in df.columns}
    required = [mapping.key_column] + [f.column for f in mapping.fields if f.required]
    missing = [c for c in required if c not in present]
    if missing:
        raise SheetStructureError(f"Sheet is missing required column(s): {', '.join(missing)}")


def _convert(spec: FieldSpec, value, owners: dict[str, str]):
    if spec.type == "text":
        return normalize.text(value)
    if spec.type == "title":
        return normalize.title(value)
    if spec.type == "email":
        return normalize.email(value)
    if spec.type == "phone_in":
        return normalize.phone_in(value)
    if spec.type == "money_inr":
        return normalize.money_inr(value)
    if spec.type == "enum":
        return normalize.enum(value, spec.values, spec.synonyms)
    if spec.type == "user_email":
        address = normalize.email(value)
        if address not in owners:
            raise ValueError(f"'{address}' is not an active CRM user")
        return owners[address]
    raise ValueError(f"Unsupported type {spec.type}")


def validate_rows(df: pd.DataFrame, mapping: Mapping, owners: dict[str, str]) -> ValidationResult:
    """owners maps lower-case user email -> CRM user id (active users only)."""
    df = df.rename(columns=lambda c: str(c).strip())
    check_columns(df, mapping)
    result = ValidationResult()

    for position, row in enumerate(df.to_dict(orient="records")):
        row_number = position + 1 + HEADER_ROWS
        if all(normalize.is_blank(v) for v in row.values()):
            continue  # fully empty line in the sheet
        raw_key = row.get(mapping.key_column)
        key = "" if normalize.is_blank(raw_key) else normalize.text(raw_key).upper()
        row_issues: list[RowIssue] = []

        if not key:
            row_issues.append(RowIssue(row_number, key, mapping.key_column, "Key is blank"))
        elif mapping.key_pattern and not mapping.key_pattern.match(key):
            row_issues.append(RowIssue(row_number, key, mapping.key_column,
                                       f"'{key}' does not match the expected key format"))

        values: dict[str, object] = {}
        for spec in mapping.fields:
            raw = row.get(spec.column)
            if normalize.is_blank(raw):
                if spec.required:
                    row_issues.append(RowIssue(row_number, key, spec.column, "Required value is blank"))
                elif mapping.blank_policy == "clear":
                    values[spec.field] = None
                continue
            try:
                values[spec.field] = _convert(spec, raw, owners)
            except ValueError as exc:
                row_issues.append(RowIssue(row_number, key, spec.column, str(exc)))

        if row_issues:
            result.issues.extend(row_issues)
        else:
            values[mapping.key_field] = key
            result.records.append(SheetRecord(row_number, key, values))
    return result
