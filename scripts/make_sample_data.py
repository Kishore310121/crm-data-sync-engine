"""Generate the synthetic sample data (fictional company "Helixa Cloud").

Outputs in data/sample/:
  crm_users.csv        CRM users (one inactive)
  crm_accounts.csv     the CRM's starting accounts (contains one duplicated key on purpose)
  accounts_sheet.xlsx  the spreadsheet to sync, typed the way people really type
  accounts_sheet.csv   same sheet as CSV

The sheet deliberately contains every case the engine must handle: unchanged rows with messy
formatting, real updates, new accounts, invalid rows, duplicate keys, an ambiguous CRM match,
an extra team column in the middle and a blank line.

    python -m scripts.make_sample_data
"""
from __future__ import annotations

import csv
import random
from pathlib import Path

import pandas as pd

OUT = Path(__file__).resolve().parent.parent / "data" / "sample"
REGION_CITIES = {
    "North": ["Delhi", "Gurugram", "Noida", "Jaipur", "Lucknow"],
    "South": ["Bengaluru", "Chennai", "Hyderabad", "Kochi", "Mysuru"],
    "East": ["Kolkata", "Bhubaneswar", "Guwahati", "Patna"],
    "West": ["Mumbai", "Pune", "Ahmedabad", "Surat", "Navi Mumbai"],
}
PREFIX = ["Apex", "Zenith", "Nimbus", "Vertex", "Orion", "Sapphire", "Crescent", "Summit", "Pinnacle", "Evergreen",
          "Horizon", "Quantum", "Bluepeak", "Silverline", "Redwood", "Northstar", "Trident", "Lotus", "Saffron",
          "Indigo", "Granite", "Falcon", "Meridian", "Cobalt", "Monsoon"]
SUFFIX = ["Logistics", "Facility Services", "Engineering", "Retail", "Telecom", "Power", "Infra", "Diagnostics",
          "Hotels", "Learning", "Freight", "Builders", "Networks", "Utilities", "Movers"]
SEGMENTS = ["SMB", "Mid-Market", "Enterprise"]
PRODUCTS = ["Field Service", "Asset Tracking", "Workforce Scheduling"]
USERS = [("usr_01", "Ananya Iyer"), ("usr_02", "Rohan Mehta"), ("usr_03", "Priya Nair"), ("usr_04", "Vikram Rao"),
         ("usr_05", "Sneha Kulkarni"), ("usr_06", "Arjun Reddy"), ("usr_07", "Kavya Menon"),
         ("usr_08", "Rahul Banerjee"), ("usr_09", "Meera Pillai"), ("usr_10", "Karthik Shetty"),
         ("usr_11", "Divya Joshi"), ("usr_12", "Nikhil Verma")]
INACTIVE_USER = "usr_12"

SHEET_COLUMNS = ["Customer Ref", "Account Name", "City", "Region", "Segment", "Owner Email",
                 "Notes (sales team)", "Contact Email", "Contact Phone", "ACV (INR)", "Product Line", "Status"]


def email_of(name: str) -> str:
    return name.lower().replace(" ", ".") + "@helixa.example"


def make_accounts(rng: random.Random) -> list[dict]:
    names, accounts = set(), []
    active_users = [u for u in USERS if u[0] != INACTIVE_USER]
    for i in range(300):
        name = f"{rng.choice(PREFIX)} {rng.choice(SUFFIX)}"
        while name in names:
            name = f"{rng.choice(PREFIX)} {rng.choice(SUFFIX)}"
        names.add(name)
        region = rng.choice(list(REGION_CITIES))
        segment = rng.choices(SEGMENTS, weights=[5, 3, 2])[0]
        acv = {"SMB": 150_000, "Mid-Market": 600_000, "Enterprise": 2_500_000}[segment]
        accounts.append({
            "id": f"acc_{i + 1:06d}",
            "external_ref": f"HX-{10001 + i}",
            "account_name": name,
            "city": rng.choice(REGION_CITIES[region]),
            "region": region,
            "segment": segment,
            "owner_id": rng.choice(active_users)[0],
            "contact_email": f"ops@{name.lower().replace(' ', '')}.example",
            "contact_phone": f"+91{rng.randint(7000000000, 9999999999)}",
            "annual_contract_value": float(round(acv * rng.uniform(0.6, 1.6), -3)),
            "product_line": "",  # new field: empty for existing accounts
            "status": rng.choices(["Prospect", "Customer", "Churned"], weights=[4, 5, 1])[0],
        })
    # a data-quality problem already in the CRM: the same key on two records
    dup = dict(accounts[149])
    dup.update(id=f"acc_{len(accounts) + 1:06d}", account_name=dup["account_name"] + " Pvt Ltd")
    accounts.append(dup)
    return accounts


def messy_phone(phone: str, rng: random.Random):
    digits = phone[3:]
    return rng.choice([phone, f"0{digits}", f"{digits[:5]} {digits[5:]}", f"+91-{digits}", int(digits)])


def messy_money(value: float, rng: random.Random):
    return rng.choice([value, f"{value:,.0f}", f"₹{value / 1e5:.2f}L"])  # same amount, three spellings


def sheet_row(acc: dict, users: dict[str, str], rng: random.Random, messy: bool = True) -> dict:
    return {
        "Customer Ref": acc["external_ref"].lower() if messy and rng.random() < 0.2 else acc["external_ref"],
        "Account Name": f"  {acc['account_name']} " if messy and rng.random() < 0.3 else acc["account_name"],
        "City": acc["city"].upper() if messy and rng.random() < 0.3 else acc["city"],
        "Region": acc["region"].lower() if messy and rng.random() < 0.3 else acc["region"],
        "Segment": ("mid market" if acc["segment"] == "Mid-Market" and messy and rng.random() < 0.5 else acc["segment"]),
        "Owner Email": users[acc["owner_id"]].upper() if messy and rng.random() < 0.2 else users[acc["owner_id"]],
        "Notes (sales team)": rng.choice(["", "", "Renewal call booked", "Asked for case studies", "Budget in Q1"]),
        "Contact Email": acc["contact_email"],
        "Contact Phone": messy_phone(acc["contact_phone"], rng) if messy else acc["contact_phone"],
        "ACV (INR)": messy_money(acc["annual_contract_value"], rng) if messy else acc["annual_contract_value"],
        "Product Line": acc["product_line"],
        "Status": acc["status"],
    }


def make_sheet(accounts: list[dict], rng: random.Random) -> list[dict]:
    users = {uid: email_of(name) for uid, name in USERS}
    active = [uid for uid in users if uid != INACTIVE_USER]
    rows = []
    # 1) 55 existing accounts, unchanged apart from formatting -> NO_CHANGE
    for acc in accounts[0:55]:
        rows.append(sheet_row(acc, users, rng))
    # 2) 30 existing accounts with real changes -> UPDATE
    for n, acc in enumerate(accounts[55:85]):
        row = sheet_row(acc, users, rng)
        kind = n % 4
        if kind == 0:
            row["Product Line"] = rng.choice(PRODUCTS)                       # new field filled in
        elif kind == 1:
            row["Owner Email"] = users[rng.choice([u for u in active if u != acc["owner_id"]])]  # owner change
        elif kind == 2:
            row["Status"] = "Customer" if acc["status"] != "Customer" else "Churned"
            row["Product Line"] = rng.choice(PRODUCTS)
        else:
            row["ACV (INR)"] = f"{round(acc['annual_contract_value'] * 1.2, -3):,.0f}"  # renewal uplift
        rows.append(row)
    # 3) 5 invalid rows on existing accounts -> INVALID
    bad = [sheet_row(a, users, rng, messy=False) for a in accounts[85:90]]
    bad[0]["Contact Email"] = "ops at example dot com"
    bad[1]["Region"] = "Central"
    bad[2]["Owner Email"] = users[INACTIVE_USER]
    bad[3]["ACV (INR)"] = "TBD"
    bad[4]["Account Name"] = ""
    rows.extend(bad)
    # 4) ambiguous: key exists twice in the CRM
    rows.append(sheet_row(accounts[149], users, rng))
    # 5) 18 new accounts -> CREATE
    for i in range(18):
        region = rng.choice(list(REGION_CITIES))
        name = f"{rng.choice(PREFIX)} {rng.choice(SUFFIX)} {rng.choice(['Solutions', 'Group', 'Services'])}"
        rows.append({
            "Customer Ref": f"HX-{10301 + i}", "Account Name": name, "City": rng.choice(REGION_CITIES[region]),
            "Region": region, "Segment": rng.choice(SEGMENTS), "Owner Email": users[rng.choice(active)],
            "Notes (sales team)": "New from expo leads", "Contact Email": f"hello@{name.lower().replace(' ', '')}.example",
            "Contact Phone": f"9{rng.randint(100000000, 999999999)}", "ACV (INR)": f"{rng.randint(2, 30)}L",
            "Product Line": rng.choice(PRODUCTS), "Status": "Prospect",
        })
    # 6) duplicate keys inside the sheet
    twin = dict(rows[19]); twin["City"] = "Pune"; twin["Notes (sales team)"] = "Copied from old tracker"
    rows.append(twin)
    new_twin = dict(rows[-4]); new_twin["Account Name"] = new_twin["Account Name"] + " (2)"
    rows.append(new_twin)
    # 7) key problems
    malformed = dict(rows[-5]); malformed["Customer Ref"] = "HX10319"
    rows.append(malformed)
    no_key = dict(rows[-5]); no_key["Customer Ref"] = ""
    rows.append(no_key)
    # 8) a blank line somebody left in the middle
    rows.insert(40, {c: "" for c in SHEET_COLUMNS})
    return rows


def main() -> None:
    rng = random.Random(2026)
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / "crm_users.csv", "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["id", "name", "email", "active"])
        for uid, name in USERS:
            writer.writerow([uid, name, email_of(name), "false" if uid == INACTIVE_USER else "true"])
    accounts = make_accounts(rng)
    pd.DataFrame(accounts).to_csv(OUT / "crm_accounts.csv", index=False)
    sheet = pd.DataFrame(make_sheet(accounts, rng), columns=SHEET_COLUMNS)
    sheet.to_excel(OUT / "accounts_sheet.xlsx", index=False, sheet_name="Accounts")
    sheet.astype(str).replace({"nan": ""}).to_csv(OUT / "accounts_sheet.csv", index=False)
    print(f"Wrote {len(USERS)} users, {len(accounts)} CRM accounts and a {len(sheet)}-row sheet to {OUT}")


if __name__ == "__main__":
    main()
