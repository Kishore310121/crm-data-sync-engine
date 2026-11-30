"""Load the mock CRM's starting data (users + accounts) from data/sample CSVs.

Reset the mock CRM to its starting state:  python -m mock_crm.seed --reset
"""
from __future__ import annotations

import argparse
import csv
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_seed(conn: sqlite3.Connection, seed_dir: Path) -> None:
    stamp = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    with open(seed_dir / "crm_users.csv", newline="", encoding="utf-8") as fh:
        users = list(csv.DictReader(fh))
    conn.executemany("INSERT INTO users(id, name, email, active) VALUES (?, ?, ?, ?)",
                     [(u["id"], u["name"], u["email"], int(u["active"] == "true")) for u in users])
    with open(seed_dir / "crm_accounts.csv", newline="", encoding="utf-8") as fh:
        accounts = list(csv.DictReader(fh))
    cols = list(accounts[0].keys())
    conn.executemany(
        f"INSERT INTO accounts({', '.join(cols)}, created_at, updated_at) VALUES ({', '.join('?' * len(cols))}, ?, ?)",
        [[(None if a[c] == "" else a[c]) for c in cols] + [stamp, stamp] for a in accounts])
    highest = max(int(a["id"].split("_")[1]) for a in accounts)
    conn.execute("UPDATE id_sequence SET n = ?", (highest,))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reset", action="store_true", help="delete the mock CRM database first")
    parser.add_argument("--db", default=str(ROOT / "data" / "mock_crm.db"))
    args = parser.parse_args()
    db = Path(args.db)
    if args.reset and db.exists():
        db.unlink()
    from .app import create_app
    create_app(db, api_key="unused", seed_dir=ROOT / "data" / "sample")
    print(f"Mock CRM ready at {db}")


if __name__ == "__main__":
    main()
