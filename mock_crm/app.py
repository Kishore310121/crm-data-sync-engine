"""Mock CRM REST API - the system the sync engine writes to.

It behaves like the APIs real integrations have to deal with:
- API-key authentication (X-API-Key)
- paged reads (max 100 per page) and bulk writes capped at 100 records
- lookups that validate references (owner_id must be an existing user)
- idempotent bulk create via the Idempotency-Key header
- fault injection: rate limiting (429 + Retry-After), random 503s, and "write succeeded but the
  response was lost" (504 after commit), switchable at runtime through /admin/faults

Run:  uvicorn mock_crm.app:default_app --factory --port 8700
"""
from __future__ import annotations

import json
import os
import random
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

MAX_BATCH = 100
ACCOUNT_FIELDS = ["external_ref", "account_name", "city", "region", "segment", "owner_id", "contact_email",
                  "contact_phone", "annual_contract_value", "product_line", "status"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE,
                                  active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY, external_ref TEXT, account_name TEXT NOT NULL, city TEXT, region TEXT, segment TEXT,
    owner_id TEXT REFERENCES users(id), contact_email TEXT, contact_phone TEXT, annual_contract_value REAL,
    product_line TEXT, status TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_accounts_ref ON accounts(external_ref);
CREATE TABLE IF NOT EXISTS idempotency (key TEXT PRIMARY KEY, response TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS id_sequence (n INTEGER NOT NULL);
"""


class AccountIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    external_ref: str = Field(min_length=1)
    account_name: str = Field(min_length=1)
    city: str | None = None
    region: str | None = None
    segment: str | None = None
    owner_id: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    annual_contract_value: float | None = Field(default=None, ge=0)
    product_line: str | None = None
    status: str | None = None


class AccountPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    external_ref: str | None = None
    account_name: str | None = None
    city: str | None = None
    region: str | None = None
    segment: str | None = None
    owner_id: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    annual_contract_value: float | None = Field(default=None, ge=0)
    product_line: str | None = None
    status: str | None = None


class BulkCreate(BaseModel):
    records: list[AccountIn] = Field(min_length=1, max_length=MAX_BATCH)


class BulkUpdate(BaseModel):
    records: list[AccountPatch] = Field(min_length=1, max_length=MAX_BATCH)


class FindRequest(BaseModel):
    ids: list[str] = Field(max_length=MAX_BATCH)


class Faults(BaseModel):
    rate_limit_per_second: int = Field(default=0, ge=0, description="0 = unlimited")
    fail_rate: float = Field(default=0.0, ge=0, le=1, description="share of API calls answered with 503")
    fail_next: int = Field(default=0, ge=0, description="answer the next N API calls with 503")
    lose_next_create_responses: int = Field(default=0, ge=0,
                                            description="commit the next N creates but answer 504")


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def create_app(db_path: Path, api_key: str, seed_dir: Path | None = None, random_seed: int | None = None) -> FastAPI:
    app = FastAPI(title="Mock CRM API", version="1.0.0",
                  description="A small CRM API with realistic limits and switchable faults, used as the "
                              "sync engine's target system.")
    lock = threading.Lock()
    rng = random.Random(random_seed)
    faults = Faults()
    window = {"second": 0, "count": 0}
    db_path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def db():
        conn = sqlite3.connect(db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    with db() as conn:
        conn.executescript(SCHEMA)
        if conn.execute("SELECT COUNT(*) FROM id_sequence").fetchone()[0] == 0:
            conn.execute("INSERT INTO id_sequence(n) VALUES (0)")
        if seed_dir and conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            from .seed import load_seed
            load_seed(conn, seed_dir)

    def next_ids(conn: sqlite3.Connection, n: int) -> list[str]:
        start = conn.execute("SELECT n FROM id_sequence").fetchone()[0]
        conn.execute("UPDATE id_sequence SET n = ?", (start + n,))
        return [f"acc_{start + i + 1:06d}" for i in range(n)]

    def require_key(x_api_key: str | None = Header(default=None)) -> None:
        if x_api_key != api_key:
            raise HTTPException(status_code=401, detail="Missing or invalid X-API-Key")

    @app.middleware("http")
    async def inject_faults(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            with lock:
                if faults.rate_limit_per_second:
                    second = int(time.time())
                    if window["second"] != second:
                        window.update(second=second, count=0)
                    window["count"] += 1
                    if window["count"] > faults.rate_limit_per_second:
                        return JSONResponse({"detail": "Rate limit exceeded"}, status_code=429,
                                            headers={"Retry-After": "1"})
                if faults.fail_next:
                    faults.fail_next -= 1
                    return JSONResponse({"detail": "Service temporarily unavailable"}, status_code=503)
                if faults.fail_rate and rng.random() < faults.fail_rate:
                    return JSONResponse({"detail": "Service temporarily unavailable"}, status_code=503)
        return await call_next(request)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/admin/faults", response_model=Faults)
    def get_faults(_: None = Depends(require_key)):
        return faults

    @app.put("/admin/faults", response_model=Faults)
    def set_faults(new: Faults, _: None = Depends(require_key)):
        nonlocal faults
        with lock:
            faults = new
        return faults

    @app.get("/api/v1/users")
    def list_users(_: None = Depends(require_key)):
        with db() as conn:
            rows = conn.execute("SELECT id, name, email, active FROM users ORDER BY id").fetchall()
        return {"data": [{**dict(r), "active": bool(r["active"])} for r in rows]}

    @app.get("/api/v1/accounts")
    def list_accounts(skip: int = Query(0, ge=0), take: int = Query(100, ge=1, le=MAX_BATCH),
                      external_ref: str | None = None, _: None = Depends(require_key)):
        with db() as conn:
            if external_ref:
                rows = conn.execute("SELECT * FROM accounts WHERE external_ref = ? ORDER BY id LIMIT ? OFFSET ?",
                                    (external_ref, take, skip)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM accounts ORDER BY id LIMIT ? OFFSET ?", (take, skip)).fetchall()
            total = conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
        return {"data": [dict(r) for r in rows], "total": total, "skip": skip, "take": take}

    @app.post("/api/v1/accounts/find")
    def find_accounts(body: FindRequest, _: None = Depends(require_key)):
        if not body.ids:
            return {"data": []}
        marks = ",".join("?" * len(body.ids))
        with db() as conn:
            rows = conn.execute(f"SELECT * FROM accounts WHERE id IN ({marks})", body.ids).fetchall()
        return {"data": [dict(r) for r in rows]}

    def check_owners(conn, owner_ids: set[str]) -> None:
        owner_ids.discard(None)
        if not owner_ids:
            return
        marks = ",".join("?" * len(owner_ids))
        known = {r[0] for r in conn.execute(f"SELECT id FROM users WHERE id IN ({marks})", list(owner_ids))}
        unknown = owner_ids - known
        if unknown:
            raise HTTPException(status_code=422, detail=f"Unknown owner_id: {', '.join(sorted(unknown))}")

    @app.post("/api/v1/accounts/bulk-create")
    def bulk_create(body: BulkCreate, idempotency_key: str | None = Header(default=None),
                    _: None = Depends(require_key)):
        with lock, db() as conn:
            if idempotency_key:
                seen = conn.execute("SELECT response FROM idempotency WHERE key = ?", (idempotency_key,)).fetchone()
                if seen:
                    return JSONResponse(json.loads(seen["response"]), headers={"Idempotent-Replay": "true"})
            check_owners(conn, {r.owner_id for r in body.records})
            ids = next_ids(conn, len(body.records))
            stamp = _now()
            conn.executemany(
                f"INSERT INTO accounts(id, {', '.join(ACCOUNT_FIELDS)}, created_at, updated_at) "
                f"VALUES (?, {', '.join('?' * len(ACCOUNT_FIELDS))}, ?, ?)",
                [(new_id, *[getattr(r, f) for f in ACCOUNT_FIELDS], stamp, stamp) for new_id, r in zip(ids, body.records)])
            response = {"created": [{"id": new_id, "external_ref": r.external_ref}
                                    for new_id, r in zip(ids, body.records)]}
            if idempotency_key:
                conn.execute("INSERT INTO idempotency(key, response, created_at) VALUES (?, ?, ?)",
                             (idempotency_key, json.dumps(response), stamp))
            lose = faults.lose_next_create_responses > 0
            if lose:
                faults.lose_next_create_responses -= 1
        if lose:  # the write is committed, but the caller never hears about it
            return JSONResponse({"detail": "Gateway timeout"}, status_code=504)
        return response

    @app.patch("/api/v1/accounts/bulk-update")
    def bulk_update(body: BulkUpdate, _: None = Depends(require_key)):
        updated, not_found = [], []
        with lock, db() as conn:
            check_owners(conn, {r.owner_id for r in body.records})
            stamp = _now()
            for rec in body.records:
                changes = rec.model_dump(exclude_unset=True, exclude={"id"})
                if not changes:
                    continue
                sets = ", ".join(f"{k} = ?" for k in changes)
                cur = conn.execute(f"UPDATE accounts SET {sets}, updated_at = ? WHERE id = ?",
                                   [*changes.values(), stamp, rec.id])
                (updated if cur.rowcount else not_found).append(rec.id)
        return {"updated": updated, "not_found": not_found}

    return app


def default_app() -> FastAPI:
    """App factory used by uvicorn --factory; settings come from the environment."""
    root = Path(__file__).resolve().parent.parent
    return create_app(
        db_path=Path(os.getenv("MOCK_CRM_DB_PATH", root / "data" / "mock_crm.db")),
        api_key=os.getenv("CRM_API_KEY", "demo-key-change-me"),
        seed_dir=root / "data" / "sample",
    )

