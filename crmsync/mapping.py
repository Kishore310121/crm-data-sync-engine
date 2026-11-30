"""Column mapping: which sheet column feeds which CRM field, and how it is validated.

The mapping lives in JSON (config/account_mapping.json) so a business analyst can add a column
without touching code. New fields are appended to the mapping; existing ones keep their order.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

FIELD_TYPES = {"text", "title", "enum", "email", "phone_in", "money_inr", "user_email"}
BLANK_POLICIES = {"ignore", "clear"}


@dataclass(frozen=True)
class FieldSpec:
    column: str
    field: str
    type: str
    required: bool = False
    values: tuple[str, ...] = ()
    synonyms: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Mapping:
    object: str
    key_column: str
    key_field: str
    key_pattern: re.Pattern | None
    blank_policy: str
    fields: tuple[FieldSpec, ...]

    @property
    def columns(self) -> list[str]:
        return [self.key_column] + [f.column for f in self.fields]

    @property
    def crm_fields(self) -> list[str]:
        return [f.field for f in self.fields]


def parse_mapping(raw: dict) -> Mapping:
    try:
        key = raw["key"]
        specs = []
        for item in raw["fields"]:
            ftype = item.get("type", "text")
            if ftype not in FIELD_TYPES:
                raise ValueError(f"Unknown field type {ftype!r} for column {item.get('column')!r}")
            if ftype == "enum" and not item.get("values"):
                raise ValueError(f"Enum column {item['column']!r} needs a 'values' list")
            specs.append(FieldSpec(
                column=item["column"], field=item["field"], type=ftype,
                required=bool(item.get("required", False)),
                values=tuple(item.get("values", ())),
                synonyms={k.lower(): v for k, v in item.get("synonyms", {}).items()},
            ))
    except KeyError as exc:
        raise ValueError(f"Mapping is missing required key {exc}") from exc

    policy = raw.get("blank_policy", "ignore")
    if policy not in BLANK_POLICIES:
        raise ValueError(f"blank_policy must be one of {sorted(BLANK_POLICIES)}")
    fields_seen = [s.field for s in specs] + [key["field"]]
    if len(fields_seen) != len(set(fields_seen)):
        raise ValueError("Each CRM field may be mapped only once")
    return Mapping(
        object=raw.get("object", "accounts"),
        key_column=key["column"],
        key_field=key["field"],
        key_pattern=re.compile(key["pattern"]) if key.get("pattern") else None,
        blank_policy=policy,
        fields=tuple(specs),
    )


def load_mapping(path: Path) -> Mapping:
    if not path.exists():
        raise FileNotFoundError(f"Mapping file not found: {path}")
    return parse_mapping(json.loads(path.read_text(encoding="utf-8")))
