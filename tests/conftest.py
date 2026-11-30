import warnings
from pathlib import Path

import pytest

warnings.filterwarnings("ignore", category=DeprecationWarning)
from fastapi.testclient import TestClient  # noqa: E402

from crmsync.crm_client import CRMClient  # noqa: E402
from crmsync.engine import SyncEngine  # noqa: E402
from crmsync.mapping import load_mapping  # noqa: E402
from crmsync.run_store import RunStore  # noqa: E402
from crmsync.sources import FileSource  # noqa: E402
from mock_crm.app import create_app  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "data" / "sample"
API_KEY = "test-key"


@pytest.fixture(scope="session")
def mapping():
    return load_mapping(ROOT / "config" / "account_mapping.json")


@pytest.fixture
def crm_http(tmp_path):
    """A freshly seeded mock CRM, served in-process."""
    app = create_app(tmp_path / "mock_crm.db", API_KEY, seed_dir=SAMPLE, random_seed=1)
    with TestClient(app) as client:
        yield client


@pytest.fixture
def sleeps():
    return []


@pytest.fixture
def client(crm_http, sleeps):
    return CRMClient(crm_http, API_KEY, max_retries=4, backoff_seconds=0.01, sleep=sleeps.append)


@pytest.fixture
def engine(client, mapping, tmp_path):
    return SyncEngine(client, RunStore(tmp_path / "runs.db"), mapping, batch_size=10)


@pytest.fixture
def sheet(tmp_path):
    return FileSource(SAMPLE / "accounts_sheet.xlsx", tmp_path / "out")


def set_faults(crm_http, **faults):
    response = crm_http.put("/admin/faults", headers={"X-API-Key": API_KEY}, json=faults)
    assert response.status_code == 200, response.text
