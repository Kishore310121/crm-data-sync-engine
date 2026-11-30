"""Unit tests: normalisers, mapping, validation and planning (no HTTP)."""
import pandas as pd
import pytest

from crmsync import normalize
from crmsync.mapping import parse_mapping
from crmsync.planner import Action, build_plan
from crmsync.validation import SheetStructureError, validate_rows

OWNERS = {"ananya.iyer@helixa.example": "usr_01", "rohan.mehta@helixa.example": "usr_02"}


@pytest.mark.parametrize("raw", ["+919845012345", "09845012345", "98450 12345", "+91-9845012345", 9845012345,
                                 9845012345.0])
def test_phone_variants_normalise_to_e164(raw):
    assert normalize.phone_in(raw) == "+919845012345"


@pytest.mark.parametrize("raw, expected", [(150000, 150000), ("1,50,000", 150000), ("₹1.5L", 150000),
                                           ("2 Cr", 20_000_000), ("75K", 75_000), ("Rs. 12,500", 12_500)])
def test_money_variants(raw, expected):
    assert normalize.money_inr(raw) == expected


@pytest.mark.parametrize("bad", ["TBD", "12 lakh-ish", "-5L"])
def test_money_rejects_non_amounts(bad):
    with pytest.raises(ValueError):
        normalize.money_inr(bad)


def test_enum_is_case_insensitive_and_supports_synonyms():
    assert normalize.enum("mid market", ("SMB", "Mid-Market"), {"mid market": "Mid-Market"}) == "Mid-Market"
    assert normalize.enum("smb", ("SMB", "Mid-Market"), {}) == "SMB"
    with pytest.raises(ValueError, match="not one of"):
        normalize.enum("Central", ("North", "South"), {})


def test_email_and_title():
    assert normalize.email("  Ops@Example.COM ") == "ops@example.com"
    with pytest.raises(ValueError):
        normalize.email("ops at example dot com")
    assert normalize.title("  NAVI   mumbai ") == "Navi Mumbai"


@pytest.mark.parametrize("bad, message", [
    ({"fields": [{"column": "A", "field": "a", "type": "magic"}]}, "Unknown field type"),
    ({"fields": [{"column": "A", "field": "a", "type": "enum"}]}, "needs a 'values' list"),
    ({"fields": [{"column": "A", "field": "a"}, {"column": "B", "field": "a"}]}, "mapped only once"),
    ({"fields": [], "blank_policy": "wipe"}, "blank_policy"),
])
def test_mapping_rejects_bad_config(bad, message):
    with pytest.raises(ValueError, match=message):
        parse_mapping({"key": {"column": "Ref", "field": "ref"}, **bad})


def sheet(rows):
    base = {"Customer Ref": "HX-10001", "Account Name": "Apex Freight", "City": "pune", "Region": "West",
            "Segment": "SMB", "Owner Email": "ananya.iyer@helixa.example", "Contact Email": "", "Contact Phone": "",
            "ACV (INR)": "", "Product Line": "", "Status": "Customer"}
    return pd.DataFrame([{**base, **r} for r in rows])


def test_validation_reports_every_problem_in_a_row(mapping):
    result = validate_rows(sheet([{"Region": "Central", "Owner Email": "ghost@helixa.example", "ACV (INR)": "TBD"}]),
                           mapping, OWNERS)
    assert not result.records
    assert {i.column for i in result.issues} == {"Region", "Owner Email", "ACV (INR)"}
    assert all(i.row_number == 2 for i in result.issues)  # first data row under the header


def test_validation_normalises_and_resolves_owner(mapping):
    result = validate_rows(sheet([{"Customer Ref": " hx-10001 ", "Owner Email": "ROHAN.MEHTA@helixa.example"}]),
                           mapping, OWNERS)
    record = result.records[0]
    assert record.key == "HX-10001"
    assert record.values["owner_id"] == "usr_02"
    assert record.values["city"] == "Pune"
    assert "contact_email" not in record.values  # blank optional cell = leave CRM value alone


def test_blank_rows_are_skipped_and_bad_keys_rejected(mapping):
    blank = {c: "" for c in sheet([{}]).columns}
    result = validate_rows(sheet([{}, blank, {"Customer Ref": "HX10002"}, {"Customer Ref": ""}]), mapping, OWNERS)
    assert len(result.records) == 1
    messages = [i.message for i in result.issues]
    assert any("expected key format" in m for m in messages) and any("Key is blank" in m for m in messages)


def test_missing_required_column_is_a_structure_error(mapping):
    with pytest.raises(SheetStructureError, match="Owner Email"):
        validate_rows(sheet([{}]).drop(columns=["Owner Email"]), mapping, OWNERS)


def crm(ref, **fields):
    base = {"id": f"acc_{ref[-3:]}", "external_ref": ref, "account_name": "Apex Freight", "city": "Pune",
            "region": "West", "segment": "SMB", "owner_id": "usr_01", "contact_email": None, "contact_phone": None,
            "annual_contract_value": 150000.0, "product_line": None, "status": "Customer"}
    return {**base, **fields}


def test_plan_covers_every_action(mapping):
    df = sheet([
        {"Customer Ref": "HX-10001"},                                   # unchanged
        {"Customer Ref": "HX-10002", "Status": "Churned"},              # update
        {"Customer Ref": "HX-10003"},                                   # new
        {"Customer Ref": "HX-10004"}, {"Customer Ref": "HX-10004"},     # duplicate in sheet
        {"Customer Ref": "HX-10005"},                                   # two CRM records
        {"Customer Ref": "HX-10006", "Region": "Central"},              # invalid
    ])
    df.loc[0, "ACV (INR)"] = "1.5L"  # same amount, different spelling
    records = [crm("HX-10001"), crm("HX-10002"), crm("HX-10005"), crm("HX-10005", id="acc_dup"), crm("HX-10099")]
    plan = build_plan(validate_rows(df, mapping, OWNERS), records, mapping)
    actions = {i.row_number: i.action for i in plan.items}
    assert actions == {2: Action.NO_CHANGE, 3: Action.UPDATE, 4: Action.CREATE, 5: Action.DUPLICATE_IN_SHEET,
                       6: Action.DUPLICATE_IN_SHEET, 7: Action.AMBIGUOUS_MATCH, 8: Action.INVALID}
    update = next(i for i in plan.items if i.action == Action.UPDATE)
    assert update.changes == {"status": {"from": "Customer", "to": "Churned"}}
    assert update.payload == {"id": "acc_002", "status": "Churned"}
    assert [m["external_ref"] for m in plan.missing_in_sheet] == ["HX-10099"]


def test_plan_without_creates_reports_missing_in_crm(mapping):
    plan = build_plan(validate_rows(sheet([{}]), mapping, OWNERS), [], mapping, allow_create=False)
    assert plan.items[0].action == Action.MISSING_IN_CRM and not plan.writable
