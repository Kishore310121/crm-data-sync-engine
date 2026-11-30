"""Build a sync plan: what would happen to every sheet row, before anything is written."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from enum import Enum

from .mapping import Mapping
from .validation import ValidationResult


class Action(str, Enum):
    CREATE = "CREATE"
    UPDATE = "UPDATE"
    NO_CHANGE = "NO_CHANGE"
    INVALID = "INVALID"
    DUPLICATE_IN_SHEET = "DUPLICATE_IN_SHEET"
    AMBIGUOUS_MATCH = "AMBIGUOUS_MATCH"
    MISSING_IN_CRM = "MISSING_IN_CRM"  # key not found and creates are switched off

    @property
    def writes(self) -> bool:
        return self in (Action.CREATE, Action.UPDATE)


@dataclass
class PlanItem:
    row_number: int
    key: str
    action: Action
    crm_id: str | None = None
    changes: dict[str, dict] = field(default_factory=dict)  # field -> {"from": old, "to": new}
    payload: dict[str, object] = field(default_factory=dict)  # what will be sent to the CRM
    message: str = ""


@dataclass
class Plan:
    items: list[PlanItem]
    missing_in_sheet: list[dict]  # CRM records whose key is not in the sheet (reported, never deleted)

    def counts(self) -> dict[str, int]:
        counts = Counter(item.action.value for item in self.items)
        return {a.value: counts.get(a.value, 0) for a in Action} | {"NOT_IN_SHEET": len(self.missing_in_sheet)}

    @property
    def writable(self) -> list[PlanItem]:
        return [i for i in self.items if i.action.writes]


def values_equal(old, new) -> bool:
    if old in (None, "") and new in (None, ""):
        return True
    if isinstance(old, (int, float)) and isinstance(new, (int, float)):
        return abs(float(old) - float(new)) < 0.005
    if isinstance(new, float) and isinstance(old, str):
        try:
            return abs(float(old) - new) < 0.005
        except ValueError:
            return False
    return old == new


def diff(crm_record: dict, values: dict, fields: list[str]) -> dict[str, dict]:
    return {f: {"from": crm_record.get(f), "to": values[f]}
            for f in fields if f in values and not values_equal(crm_record.get(f), values[f])}


def build_plan(validation: ValidationResult, crm_records: list[dict], mapping: Mapping,
               allow_create: bool = True) -> Plan:
    key_field = mapping.key_field

    # how many sheet rows (valid or not) carry each key
    rows_per_key: dict[str, set[int]] = defaultdict(set)
    for record in validation.records:
        rows_per_key[record.key].add(record.row_number)
    for issue in validation.issues:
        if issue.key:
            rows_per_key[issue.key].add(issue.row_number)

    crm_by_key: dict[str, list[dict]] = defaultdict(list)
    for rec in crm_records:
        if rec.get(key_field):
            crm_by_key[str(rec[key_field]).upper()].append(rec)

    items: list[PlanItem] = []
    for record in validation.records:
        matches = crm_by_key.get(record.key, [])
        if len(rows_per_key[record.key]) > 1:
            others = sorted(rows_per_key[record.key] - {record.row_number})
            items.append(PlanItem(record.row_number, record.key, Action.DUPLICATE_IN_SHEET,
                                  message=f"Key also on sheet row(s) {', '.join(map(str, others))}"))
        elif len(matches) > 1:
            ids = ", ".join(m["id"] for m in matches)
            items.append(PlanItem(record.row_number, record.key, Action.AMBIGUOUS_MATCH,
                                  message=f"Key matches {len(matches)} CRM records ({ids}); merge them first"))
        elif not matches:
            if allow_create:
                payload = {k: v for k, v in record.values.items() if v is not None}
                items.append(PlanItem(record.row_number, record.key, Action.CREATE, payload=payload,
                                      message="New record"))
            else:
                items.append(PlanItem(record.row_number, record.key, Action.MISSING_IN_CRM,
                                      message="No CRM record with this key (creates are switched off)"))
        else:
            crm = matches[0]
            changes = diff(crm, record.values, mapping.crm_fields)
            if changes:
                payload = {"id": crm["id"], **{f: c["to"] for f, c in changes.items()}}
                items.append(PlanItem(record.row_number, record.key, Action.UPDATE, crm["id"], changes, payload,
                                      message=f"{len(changes)} field(s) changed"))
            else:
                items.append(PlanItem(record.row_number, record.key, Action.NO_CHANGE, crm["id"],
                                      message="Already up to date"))

    issues_by_row: dict[int, list] = defaultdict(list)
    for issue in validation.issues:
        issues_by_row[issue.row_number].append(issue)
    for row_number, row_issues in issues_by_row.items():
        message = "; ".join(f"{i.column}: {i.message}" for i in row_issues)
        items.append(PlanItem(row_number, row_issues[0].key, Action.INVALID, message=message))

    sheet_keys = set(rows_per_key)
    missing = [{"id": r["id"], key_field: r.get(key_field), "account_name": r.get("account_name")}
               for r in crm_records if str(r.get(key_field, "")).upper() not in sheet_keys]

    items.sort(key=lambda i: i.row_number)
    return Plan(items=items, missing_in_sheet=missing)
