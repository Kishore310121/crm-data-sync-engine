# CRM Data Synchronisation Engine

Keeps a CRM in step with the spreadsheet a business team actually works in. The engine
validates every row, matches it to CRM records by a unique key, shows exactly what would
change, then applies the changes through the CRM's REST API. It retries safely, skips records
someone else edited in the meantime, verifies each write by reading it back, and writes the
results into new columns of the sheet.

**Python · FastAPI · httpx · Pandas · SQLite · Google Sheets API (gspread)**, with a mock CRM
API to sync against and synthetic data for a fictional company, *Helixa Cloud*.

![Run report: field-level changes, all verified](docs/screenshots/01_run_report.png)

> **About this project.** In my work as a Product Associate on CRM implementations, I
> regularly map spreadsheet data to CRM records: finding accounts with no CRM match, checking
> account-owner information, adding new product fields, and making sure new sheet columns are
> appended without disturbing the existing column order. This repository is an **independent
> build** of that kind of integration, written from scratch. It contains no employer or client
> code, data, URLs or credentials.

---

## Problem statement

Teams keep account lists in spreadsheets, and the CRM has to match. Copying rows by hand, or
running a naive script, goes wrong in predictable ways:

| What goes wrong | How the engine handles it |
|---|---|
| Messy typing: `" mumbai "`, `MUMBAI`; `98450 12345` vs `+91-9845012345`; `₹1.5L` vs `1,50,000` | Normalised before comparing, so formatting alone never counts as a change |
| A bad value in one column | The row is rejected with **every** problem listed; it is never half-synced |
| Owner given as an email the CRM doesn't know, or a former employee | Looked up against active CRM users and flagged |
| The same key twice in the sheet | Both rows held back as `DUPLICATE_IN_SHEET` |
| The same key on two CRM records | `AMBIGUOUS_MATCH`, so the duplicates get merged before syncing |
| Blank cells | Treated as "leave the CRM value alone" (configurable), never as "wipe it" |
| Rate limits (429), 5xx errors, timeouts | Retried with `Retry-After` or exponential backoff |
| A create times out after the CRM already saved it | The retry sends the same **Idempotency-Key**, so no duplicate is created |
| Someone edits the record in the CRM between review and apply | Optimistic concurrency check: the item becomes `CONFLICT` and their edit is kept |
| "Success" responses that didn't actually stick | Every write is **read back and compared** |
| CRM records missing from the sheet | Reported only, never deleted |

## Business use case

A sales-ops analyst maintains *Accounts* in Google Sheets or Excel: new accounts from an event,
owner reassignments, a new **Product Line** column, contract value updates after renewals.
They upload the sheet, review the plan ("17 new, 30 updates, 7 rows need fixing"), apply it,
and get the sheet back with a status per row, so they can fix rejected rows and re-run.

## How it works

```mermaid
flowchart LR
    S[Sheet<br/>CSV · Excel · Google Sheets] --> V[Validate & normalise<br/>mapping.json]
    U[(CRM users)] --> V
    V --> P[Plan<br/>match on key · diff fields]
    C[(CRM accounts)] --> P
    P -->|stored, reviewed| R[(Run store<br/>SQLite)]
    R --> A[Apply<br/>conflict check · batches ≤100<br/>retries · idempotency]
    A --> CRM[CRM REST API]
    A --> VER[Verify<br/>read back + compare]
    VER --> W[Write back<br/>append result columns]
    VER --> REP[HTML / CSV report]
```

### Plan actions

| Action | Meaning | Written? |
|---|---|---|
| `CREATE` | Key not in the CRM | ✅ |
| `UPDATE` | Matched one record; at least one field differs (diff shown per field) | ✅ |
| `NO_CHANGE` | Matched and identical after normalisation | – |
| `INVALID` | Failed validation; every problem in the row is listed | – |
| `DUPLICATE_IN_SHEET` | Key appears on more than one sheet row | – |
| `AMBIGUOUS_MATCH` | Key matches more than one CRM record | – |
| `MISSING_IN_CRM` | Key not in the CRM and creates are switched off (`--no-create`) | – |

After apply, each row's status is one of `VERIFIED`, `MISMATCH`, `CONFLICT`, `FAILED` or `SKIPPED`.

## Quick start

Requires Python 3.12.

```bash
git clone https://github.com/Kishore310121/crm-data-sync-engine.git
cd crm-data-sync-engine
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

python -m crmsync demo
```

`demo` needs no servers. It starts the mock CRM in-process, makes a dry run of the sample
sheet, switches on faults (rate limit, two 503s, a create whose response is lost), applies the
plan, then re-plans to show the sync is idempotent:

```
1) Dry run (nothing is written)
  Plan:    CREATE=17, UPDATE=30, NO_CHANGE=54, INVALID=7, DUPLICATE_IN_SHEET=4, AMBIGUOUS_MATCH=1, NOT_IN_SHEET=209
2) Switching on CRM faults: 8 calls/s limit, next 2 calls fail with 503, first create's response is lost after commit
3) Apply the reviewed plan, verify by re-reading, write results back to a copy of the sheet
  Result:  SKIPPED=66, VERIFIED=47
  API calls: 17, retries: 4
4) Same sheet again: everything should now be NO_CHANGE (idempotent sync)
  Plan:    NO_CHANGE=101, INVALID=7, DUPLICATE_IN_SHEET=4, AMBIGUOUS_MATCH=1, NOT_IN_SHEET=209
```

### Running it as services

```bash
# terminal 1: the mock CRM (target system), docs at http://localhost:8700/docs
python -m mock_crm.seed --reset
uvicorn mock_crm.app:default_app --factory --port 8700

# terminal 2: the sync engine API, docs at http://localhost:8800/docs
uvicorn service.api:default_app --factory --port 8800
```

**CLI**

```bash
python -m crmsync plan  --source data/sample/accounts_sheet.xlsx      # dry run, prints run id
python -m crmsync apply <run_id>                                     # applies and writes back to the same sheet
python -m crmsync sync  --source data/sample/accounts_sheet.csv --apply
python -m crmsync plan  --gsheet <spreadsheet-id> --worksheet Accounts
python -m crmsync runs
```

**REST API**

```bash
curl -F "file=@data/sample/accounts_sheet.xlsx" http://localhost:8800/runs        # plan
curl "http://localhost:8800/runs/<run_id>/items?action=INVALID"                    # review
curl -X POST http://localhost:8800/runs/<run_id>/apply                              # apply
open  http://localhost:8800/runs/<run_id>/report                                    # HTML report
```

| Endpoint | Purpose |
|---|---|
| `POST /runs` | Upload `.csv`/`.xlsx` (≤5 MB) and create a plan; `allow_create` form field |
| `POST /runs/google-sheet` | Plan from a Google Sheet `{spreadsheet_id, worksheet}` |
| `GET /runs`, `GET /runs/{id}` | Run history and summary |
| `GET /runs/{id}/items?action=&status=` | Per-row plan and results |
| `GET /runs/{id}/missing-in-sheet` | CRM records not in the sheet |
| `GET /runs/{id}/events` | Execution log |
| `POST /runs/{id}/apply` | Apply a `PLANNED` run (409 if already applied) |
| `GET /runs/{id}/report`, `/results.csv` | HTML report and CSV |

| | |
|---|---|
| ![Invalid rows explained](docs/screenshots/02_invalid_rows.png) | ![Engine API](docs/screenshots/03_engine_api_docs.png) |

### Write-back

Results are added as **new columns on the right**: `sync_action`, `sync_status`, `crm_id`,
`sync_message`, `synced_at`. Existing columns, including team columns the engine doesn't map
such as *Notes (sales team)*, keep their order and values. Re-running refreshes the same
columns instead of adding more. Excel and CSV inputs are written to a copy in `output/`. In
Google Sheets, only the five result columns are updated, one range per column, so no other
cell or formula is touched.

### Google Sheets setup (optional)

1. Create a Google Cloud service account, enable the Sheets API, and download its JSON key.
2. Share the spreadsheet with the service account's email address (Editor).
3. Set `GOOGLE_SERVICE_ACCOUNT_FILE=/path/to/key.json` in `.env`. The key is git-ignored.

The Google adapter is unit-tested against a fake worksheet. The sample data and demo use local
files, so no Google account is needed to try the project.

## Configuration

**Column mapping** (`config/account_mapping.json`) controls which sheet column feeds which CRM
field and how it's validated. Supported types are `text`, `title`, `enum` (with synonyms),
`email`, `phone_in`, `money_inr` and `user_email` (resolved to a CRM user id). Adding a column
is a config change, not a code change.

```json
{"column": "Product Line", "field": "product_line", "type": "enum",
 "values": ["Field Service", "Asset Tracking", "Workforce Scheduling"]}
```

**Environment** (`.env.example`):

| Variable | Default | Purpose |
|---|---|---|
| `CRM_BASE_URL`, `CRM_API_KEY` | `http://localhost:8700`, demo key | Target CRM |
| `SYNC_BATCH_SIZE` | `100` | Records per write call (1–100) |
| `SYNC_MAX_RETRIES`, `SYNC_BACKOFF_SECONDS` | `5`, `0.5` | Retry policy |
| `SYNC_RUN_DB_PATH`, `SYNC_OUTPUT_DIR` | `data/sync_runs.db`, `output` | Run log and reports |
| `GOOGLE_SERVICE_ACCOUNT_FILE` | – | Enables Google Sheets sources |

## Project structure

```
crm-data-sync-engine/
├── crmsync/                 # the engine (no web framework code)
│   ├── mapping.py           # mapping config + validation of the config itself
│   ├── normalize.py         # phone, money, enum, email, text normalisers
│   ├── validation.py        # row validation, all issues per row
│   ├── planner.py           # matching, diffs, duplicates, plan actions
│   ├── crm_client.py        # REST client: paging, batching, retries, idempotency
│   ├── engine.py            # plan / apply / conflict check / verify / write-back
│   ├── run_store.py         # SQLite: runs, per-row items, execution log
│   ├── sources.py           # CSV, Excel, Google Sheets read + write-back
│   ├── reporting.py         # HTML + CSV reports
│   └── cli.py               # python -m crmsync ...
├── service/api.py           # FastAPI for the engine
├── mock_crm/                # FastAPI mock CRM with fault injection + seed loader
├── config/account_mapping.json
├── data/sample/             # synthetic CRM seed + messy input sheet (.xlsx and .csv)
├── scripts/                 # sample-data generator, screenshot capture
├── docs/                    # design notes, screenshots
└── tests/                   # 44 tests
```

## Testing

```bash
pip install -r requirements-dev.txt
pytest -q
```

There are 44 tests:
- **Normalisers and mapping**: phone, money, enum and email edge cases; bad mapping configs
  are rejected.
- **Validation and planning**: all issues reported per row; owner lookup; key format;
  blank-cell policy; every plan action.
- **HTTP client** with scripted responses: backoff growth, `Retry-After`, no retry on 4xx,
  giving up after max retries, paging, batch limits.
- **End to end** against the in-process mock CRM:
  - exact plan counts on the sample sheet
  - apply under injected faults with **no duplicate creates**
  - re-plan is all `NO_CHANGE`
  - a concurrent CRM edit becomes `CONFLICT` and survives
  - a run applies only once
  - an outage marks the run `FAILED`
  - write-back keeps column order
  - Google Sheets write-back touches only the result columns
- **REST API**: upload → plan → review → apply → report; CSV without creates; 404, 409, 415
  and 422 cases.

## Design notes

Why plan and apply are separate, how idempotency and conflict detection work, and what I would
change for production: [docs/design.md](docs/design.md).

## Future improvements

- Opportunities and contacts as additional mapped objects (one mapping file each), with
  parent lookups (opportunity → account)
- Scheduled syncs, with only changed rows read using a hash per row
- Fuzzy matching suggestions for rows with no key (name + city similarity)
- PostgreSQL run store and a Docker Compose setup for the two services
- Approval step: a second user signs off a plan before it can be applied

## License

MIT. See [LICENSE](LICENSE).
