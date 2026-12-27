# Warehouse REST API

Use the integration adapter on port 8000. Its API keys are separate from the simulator keys used by the adapter on port 8001. Start both services for a manual sync. A data or profile request only needs the adapter and PostgreSQL.

Each request uses the existing DRF API key authenticator. The authenticated identity selects the bank. The required tenant ID must match that identity. The loan type must be RETAIL or COMMERCIAL. Never put an API key in a URL. Use HTTPS outside a local demonstration. Responses are private and must not be cached.

| Method and path | Input | Successful result |
| --- | --- | --- |
| POST /api/sync | JSON object with tenant_id and loan_type | Run summary plus active version and totals |
| GET /api/data | tenant_id, loan_type and optional kind, limit, after, version | A page from the current published data |
| GET /api/profiling | tenant_id, loan_type and optional version | Current loan and payment profiles |
| GET /api/sync-runs | tenant_id, loan_type and optional run_id | Last ten attempts or one matching run including safe issue examples |

Use these paths without a trailing slash. A manual sync uses the same service and lock as the polling worker. It returns after the run finishes. A new valid version gives SUCCEEDED. Retrying that version gives SKIPPED with zero new rows read. The active counts still describe the stored portfolio. If the worker has already picked up a new upload, a manual sync may see a busy portfolio or the current version.

## Local example

Run this from the project root in the active Python environment. It reads a local key and prints summaries only. A successful POST can replace the selected portfolio if a newer valid version exists. For a read-only example omit the first request.

```python
from pathlib import Path
import requests

base = "http://127.0.0.1:8000/api/"
scope = {"tenant_id": "BANK001", "loan_type": "COMMERCIAL"}
with requests.Session() as client:
    client.trust_env = False
    client.headers["X-API-Key"] = Path("local_data/api_keys/BANK001.key").read_text().strip()
    sync = client.post(base + "sync", json=scope, timeout=(3, 120), allow_redirects=False)
    sync.raise_for_status()
    print(sync.json()["status"])

    page = client.get(base + "data", params=scope, timeout=30, allow_redirects=False)
    page.raise_for_status()
    data = page.json()
    print(data["version"], data["loan_count"], data["payment_count"])

    profile = client.get(
        base + "profiling",
        params={**scope, "version": data["version"]},
        timeout=60,
        allow_redirects=False,
    )
    profile.raise_for_status()
    print(profile.json()["loans"]["fields"]["original_loan_amount"])
```

## Paging and consistency

The default page has at most 100 loans. Choose kind=PAYMENT for installments. The maximum limit is 500. Each result includes tenant_id, loan_type, version, synced_at, loan_count, payment_count, kind, total_count, records and next_cursor. Each record contains the normalized fields of just that schema. Money and rates are exact decimal strings. Dates use YYYY-MM-DD. Counts are integers, missing values are JSON null and boolean values remain booleans.

Send next_cursor back as the after parameter with the same portfolio and kind. Stop at null. The signed token contains internal numeric positions, dataset and version. It contains no account number or customer ID. It is neither a secret nor a credential. Every request checks the API key again. Loans are ordered by internal loan ID, payments by internal loan ID and installment number. The query reads at most one extra row to detect the next page. A join retrieves payment account numbers in that same query.

Use version to require the same publication across the two datasets and the profile. A newer publication invalidates the previous cursor. Restart all related reads after HTTP 409. This API has no archived warehouse snapshots.

## Statistics

The profile returns the same portfolio metadata and separate loans and payments objects. Each has row_count and a fields dictionary. The dictionary includes the 27 retail or 32 commercial loan fields and all 14 payment fields. For each applicable field it reports type, missing_count and missing_pct. The percentage is the count of nulls divided by that table's row count times 100, rounded to six decimal places. It is null for an empty table. Zero and false are present values. Blank optional inputs become null during normalization.

* Numeric amounts, rates, installment numbers, counts, durations and integer ratings have min, max, avg and stddev over non-null values. PostgreSQL uses population standard deviation. One observation has deviation zero. An entirely missing measure has four null statistics. Decimal results use strings to avoid binary floating point rounding.
* Categories include text codes, status, frequency and the insurance flag. unique_count counts non-null groups. most_frequent and most_frequent_count describe the largest group. Ties use ascending C collation for text and false before true for booleans. No observed categories gives zero groups, a null winner and zero occurrences.
* Identifiers and dates report missingness without computing meaningless averages. The profile contains no customer or account values.

PostgreSQL computes numeric aggregates and counts in one query per table. Each category uses one grouped query and returns a single winner with a window count of distinct groups. The number of queries depends on the schema. It does not increase with the number of records. The application computes profiles on demand, so repeated calls repeat this database work.

Only a successful atomic publication replaces the current rows and advances the version. Each response rechecks the version after all database reads. A failed run leaves the data and therefore its profile intact.

## Errors and operating limits

| HTTP status | Meaning |
| --- | --- |
| 400 | Missing, duplicated, unknown or invalid input, or a cursor for the wrong portfolio or dataset |
| 401 | Missing, invalid or revoked adapter API key |
| 403 | Valid key, different requested tenant |
| 404 | No active data, no bank snapshot at the start of a sync, or no run in this scope |
| 405 or 415 | Unsupported method or body media type |
| 409 | Busy portfolio, stale source, publication conflict or changed read version |
| 422 | Candidate rejected by validation. Inspect errors and examples. The active state is preserved. |
| 500 | An unexpected failure. No third-party error message is returned to the caller. |
| 502 or 503 | Source or processing failure, or an unavailable dependency |

Validation examples expose a code, severity, row number, kind and field when available. They never include the source record. Run totals count rows read during that attempt. Do not add them to the active totals. For large files keep the independent polling worker running. A synchronous manual request can exceed the HTTP timeout. Check sync-runs before retrying. See the [200 MB integration results](BENCHMARK_RESULTS.md) for measured transfer times, memory use and rejection checks.

## Tests

From the repository root run `python -m pytest -q tests/test_warehouse_api.py`. The tests use the disposable PostgreSQL test database, generated keys and synthetic records. They exercise real DRF routing and warehouse publication with simulated bank and Rust responses. The separate task example suite exercises the release Rust binary.
