"""Settings read from environment variables (see .env.example)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")


def _int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    try:
        return int(raw) if raw else default
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc


def _float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    try:
        return float(raw) if raw else default
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc


def _path(name: str, default: str) -> Path:
    path = Path(os.getenv(name, "").strip() or default)
    return path if path.is_absolute() else PROJECT_ROOT / path


@dataclass(frozen=True)
class Settings:
    crm_base_url: str
    crm_api_key: str
    mapping_path: Path
    run_db_path: Path
    output_dir: Path
    batch_size: int
    max_retries: int
    backoff_seconds: float
    http_timeout: float
    google_service_account_file: str
    log_level: str


def get_settings() -> Settings:
    batch_size = _int("SYNC_BATCH_SIZE", 100)
    if not 1 <= batch_size <= 100:
        raise ValueError("SYNC_BATCH_SIZE must be between 1 and 100 (the CRM rejects larger batches)")
    return Settings(
        crm_base_url=os.getenv("CRM_BASE_URL", "http://localhost:8700").rstrip("/"),
        crm_api_key=os.getenv("CRM_API_KEY", "demo-key-change-me"),
        mapping_path=_path("SYNC_MAPPING_PATH", "config/account_mapping.json"),
        run_db_path=_path("SYNC_RUN_DB_PATH", "data/sync_runs.db"),
        output_dir=_path("SYNC_OUTPUT_DIR", "output"),
        batch_size=batch_size,
        max_retries=_int("SYNC_MAX_RETRIES", 5),
        backoff_seconds=_float("SYNC_BACKOFF_SECONDS", 0.5),
        http_timeout=_float("SYNC_HTTP_TIMEOUT", 15.0),
        google_service_account_file=os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "").strip(),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
    )
