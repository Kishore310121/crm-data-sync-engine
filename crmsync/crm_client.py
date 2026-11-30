"""HTTP client for the CRM REST API, with paging, batching and safe retries.

Retry rules:
- 429 Too Many Requests: wait for the server's Retry-After, then retry.
- 5xx and network errors/timeouts: exponential backoff with jitter, then retry.
- Other 4xx: never retried, because the request itself is wrong.

Creates are not naturally idempotent: if a create times out, the server may have written the
records anyway. Every bulk create therefore carries an Idempotency-Key, so a retry returns the
original result instead of creating duplicates.
"""
from __future__ import annotations

import random
import time
from typing import Callable, Iterable

import httpx

from .logging_setup import get_logger

log = get_logger(__name__)

RETRYABLE_STATUS = {429, 500, 502, 503, 504}
MAX_BATCH = 100


class CRMError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, body: str = ""):
        super().__init__(message)
        self.status = status
        self.body = body


def chunked(items: list, size: int) -> Iterable[list]:
    for start in range(0, len(items), size):
        yield items[start:start + size]


class CRMClient:
    def __init__(self, http: httpx.Client, api_key: str, max_retries: int = 5, backoff_seconds: float = 0.5,
                 sleep: Callable[[float], None] = time.sleep, page_size: int = 100):
        self.http = http
        self.api_key = api_key
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds
        self.sleep = sleep
        self.page_size = page_size
        self.request_count = 0
        self.retry_count = 0

    @classmethod
    def from_url(cls, base_url: str, api_key: str, timeout: float = 15.0, **kwargs) -> "CRMClient":
        return cls(httpx.Client(base_url=base_url, timeout=timeout), api_key, **kwargs)

    # ------------------------------------------------------------ transport
    def _delay(self, attempt: int, response: httpx.Response | None) -> float:
        if response is not None and response.status_code == 429:
            try:
                return max(0.0, float(response.headers.get("Retry-After", "1")))
            except ValueError:
                return 1.0
        return self.backoff_seconds * (2 ** attempt) + random.uniform(0, self.backoff_seconds)

    def request(self, method: str, path: str, *, json=None, params=None, headers=None) -> dict:
        all_headers = {"X-API-Key": self.api_key, **(headers or {})}
        for attempt in range(self.max_retries + 1):
            response = None
            self.request_count += 1
            try:
                response = self.http.request(method, path, json=json, params=params, headers=all_headers)
                if response.status_code < 400:
                    return response.json() if response.content else {}
                if response.status_code not in RETRYABLE_STATUS:
                    raise CRMError(f"{method} {path} failed with HTTP {response.status_code}: {response.text[:300]}",
                                   response.status_code, response.text)
                reason = f"HTTP {response.status_code}"
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                reason = type(exc).__name__
            if attempt == self.max_retries:
                raise CRMError(f"{method} {path} still failing after {self.max_retries} retries ({reason})",
                               response.status_code if response is not None else None)
            delay = self._delay(attempt, response)
            self.retry_count += 1
            log.warning("%s %s: %s, retry %d/%d in %.1fs", method, path, reason, attempt + 1,
                        self.max_retries, delay)
            self.sleep(delay)
        raise AssertionError("unreachable")

    # ------------------------------------------------------------ reads
    def list_active_users(self) -> dict[str, str]:
        """lower-case email -> user id, active users only."""
        users = self.request("GET", "/api/v1/users")["data"]
        return {u["email"].lower(): u["id"] for u in users if u.get("active", True)}

    def list_accounts(self) -> list[dict]:
        records, skip = [], 0
        while True:
            page = self.request("GET", "/api/v1/accounts", params={"skip": skip, "take": self.page_size})
            rows = page["data"]
            records.extend(rows)
            if len(rows) < self.page_size:
                return records
            skip += self.page_size

    def get_accounts(self, ids: list[str]) -> list[dict]:
        found = []
        for batch in chunked(ids, MAX_BATCH):
            found.extend(self.request("POST", "/api/v1/accounts/find", json={"ids": batch})["data"])
        return found

    # ------------------------------------------------------------ writes
    def create_accounts(self, records: list[dict], idempotency_key: str) -> list[dict]:
        if len(records) > MAX_BATCH:
            raise ValueError(f"At most {MAX_BATCH} records per create call")
        body = self.request("POST", "/api/v1/accounts/bulk-create", json={"records": records},
                            headers={"Idempotency-Key": idempotency_key})
        return body["created"]

    def update_accounts(self, records: list[dict]) -> dict:
        if len(records) > MAX_BATCH:
            raise ValueError(f"At most {MAX_BATCH} records per update call")
        return self.request("PATCH", "/api/v1/accounts/bulk-update", json={"records": records})

    def close(self) -> None:
        self.http.close()
