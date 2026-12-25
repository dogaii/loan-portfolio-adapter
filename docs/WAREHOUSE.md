# Importing a portfolio

The adapter uses the PostgreSQL connection for `warehouse_db`. It reads a single
published version from the external bank over HTTP. The bank database and
credentials remain separate. The local operator must already have access to
the project's bank keys. A future HTTP endpoint must resolve the portfolio from
the authenticated tenant before calling `sync_portfolio`.

## Running a check and publishing

Run the bank service on port 8001 and build the release Rust executable.
Apply the adapter migrations. For a bank that currently offers version 2, run

```bash
python manage.py sync_portfolio BANK001 COMMERCIAL --expect-version 2
python manage.py sync_portfolio BANK001 COMMERCIAL --expect-version 2 --publish
python manage.py sync_portfolio BANK001 COMMERCIAL --expect-version 2 --publish
```

The default check writes a run summary and temporary rows, then clears those
rows. Only `--publish` can change the active portfolio. Each invocation reads
the bank metadata again. The optional version guard stops the run if a newer
file arrived after review. Omitting it selects the latest published version.

| Outcome | Meaning |
|---|---|
| CHECKED | The candidate passed all checks. Active data is unchanged. |
| SUCCEEDED | Both files and their active version were committed together. |
| SKIPPED | The requested version is already active. No rows were downloaded. |
| FAILED | Inspect the error codes and the bounded examples for that run. |

A busy portfolio rejects a concurrent request before creating another run.
Repeated checks are allowed. A repeated publication of the same active
version returns SKIPPED. A failed import can be retried. The automatic polling
schedule and its policy for previously rejected versions are separate work.

## What the tables store

- `SyncRun` records the portfolio, source version, trigger, status, timestamps,
  counts and issue summaries. It keeps at most three examples per issue code
  and 24 per severity. Reports contain no source rows or payment amounts.
- `StagedLoan` and `StagedPayment` hold one candidate per run. PostgreSQL COPY
  loads normalized values a page at a time. Source row numbers restart for
  each file. Rust checks and normalizes fields using the
  [validation rules](VALIDATION_RULES.md).
- `Loan` holds the active loans. The business key is the portfolio and the
  account number. Only the chosen subtype's columns are populated. The
  database stores dates, integers, booleans, codes and exact decimal numbers.
- `Payment` points to a single current loan. The loan supplies its account
  number and portfolio. This keeps the tenant and loan type consistent.
  Each installment number occurs at most once per loan.
- `WarehouseState` holds the active source version, rate unit, publication
  and sync times and row counts. An empty portfolio has no state row.

## Failure handling

Bank GETs have a limit of three attempts, normally separated by 0.5 and 1
second. Each retry keeps the same parameters. A short numeric Retry-After
can extend a pause up to five seconds. Authentication failures, invalid JSON
and TLS failures stop immediately. Long or unrecognized Retry-After values
end the attempt to prevent an early request.

The import takes a PostgreSQL session advisory lock for one portfolio.
Use a dedicated database session or session pooling for this worker.
The next lock holder clears abandoned candidate rows and marks unfinished
attempts as interrupted. Other portfolios remain independent.

A field error stops publication. After the row counts match, grouped SQL
queries count duplicate loans and installments beyond the first occurrence.
A payment must have a matching loan in the same run. A loan without payments
raises a warning. Other tenants, earlier versions and different loan types
cannot supply missing matches.

The final transaction locks the portfolio again and checks the active
version. It removes only that portfolio's payments and loans, inserts the
new rows using set-based SQL and verifies both insert counts. The state and
success flag commit together with the rows. A write failure rolls everything
back. The failure summary is recorded separately. Staging rows are removed
after success, rejection or a completed check.

## Tests and remaining work

Run `python -m pytest -q tests/test_warehouse.py` against the disposable
PostgreSQL test database. These tests use a simulated bank and processor.
They exercise real PostgreSQL constraints, locks, staging, rollback and
cross-file checks, including a 1,000 to 2,000 loan replacement.

The operator command is the current entry point. Public API authorization,
scheduled checks, profile publication in the same transaction, the dashboard
and the 200 MB benchmark still require separate verification.
