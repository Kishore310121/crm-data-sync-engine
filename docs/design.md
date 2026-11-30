# Design notes

## 1. Plan and apply are separate steps

Bulk updates to a production CRM should never be a single "run the script" action. The plan is
a stored, reviewable artefact: per-row actions, field-level diffs and validation messages.
`apply` executes **exactly that plan** (it never re-reads the sheet), so what was reviewed is
what gets written. A run can be applied only once (`PLANNED → APPLYING → COMPLETED`).

## 2. Normalise before comparing

A diff is only useful if formatting noise is removed first. Values are normalised to a
canonical form before comparison:
- phone numbers to E.164
- money to a float (₹1.5L = 150000)
- enums to their canonical spelling, with synonyms
- cities to title case

The sample sheet deliberately contains 54 rows that differ from the CRM *only* in formatting,
and all 54 plan as `NO_CHANGE`.

## 3. Blank means "no change" by default

In a shared sheet, an empty cell usually means "I didn't fill this in", not "erase this in the
CRM". The default `blank_policy: "ignore"` leaves CRM values alone. `"clear"` is available
when the sheet is the system of record.

## 4. Safe retries: why idempotency keys matter

Retrying a read is always safe. Retrying a **create** is not: if the CRM saved the batch and the
response was lost (a timeout or 504), a naive retry creates duplicates. Each create batch
carries an `Idempotency-Key` (`<run_id>-create-<n>`). The CRM stores the first response under
that key and replays it for any retry. The mock CRM can simulate exactly this failure
(`lose_next_create_responses`), and a test checks that no account exists twice afterwards.

Updates are naturally idempotent (setting a field to X twice gives X), so they are retried
without a key.

Retry policy:
- `429` → wait for `Retry-After`
- `5xx`, timeouts and connection errors → exponential backoff with jitter
- any other `4xx` → no retry; the batch is marked `FAILED` with the server's message

## 5. Optimistic concurrency

Between review and apply, someone may edit a record in the CRM. Before writing, the engine
re-reads every record it plans to update and compares the current value with the plan's
`from` value. If they differ, the item becomes `CONFLICT` and is not written, so the other
person's edit wins and the sheet owner is told. For creates, the engine checks that no record
with the key appeared in the meantime.

## 6. Verify by reading back

A `200 OK` from a bulk endpoint does not guarantee every field stuck: an asynchronous worker
can fail later, or a field can be silently dropped. After apply, every written record is read
back and compared with what was sent. The result is `VERIFIED` or `MISMATCH` with the fields
listed.

## 7. Batches of at most 100

The CRM caps bulk calls at 100 records, and the engine enforces the same limit client-side.
Smaller batches also limit the blast radius: if a batch fails, the error points to 100 rows,
not the whole sheet.

## 8. Never delete

CRM records that are not in the sheet are listed (`missing-in-sheet`) but never removed. A sheet
is usually a slice of the data, not the whole truth.

## 9. Write-back respects the sheet

People build filters, formulas and habits around column positions. Results are therefore added
as columns on the right, refreshed in place on later runs, and never inserted between existing
columns. In Google Sheets, each result column is written as its own range, so no other cell
is rewritten.

## What I would add for production

- Authentication and roles on the engine API (who may apply, who may only plan)
- A queue/worker for large sheets, so `apply` returns immediately and progress is polled
- Structured JSON logs and metrics (rows per minute, retry rate, conflict rate)
- PostgreSQL instead of SQLite for concurrent users
- Secrets from a vault rather than `.env`
