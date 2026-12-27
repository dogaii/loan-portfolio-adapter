# Architecture

A portfolio is the pair **(bank, loan type)**. The bank service keeps versioned source data. The warehouse serves just the latest **successfully validated** publication for each portfolio. These version numbers can differ. For example, the bank may hold v3 while the dashboard continues to show v2 because v3 contains an installment for an unknown loan.

## Runtime and ownership

```mermaid
flowchart TD
    Browser["Dashboard user"] -->|"Session and CSRF"| Web["Django adapter"]
    Client["REST client"] -->|"Adapter API key"| Web
    Web -->|"Upload both CSVs"| Bank["Django bank simulator"]
    Web -->|"Manual sync"| Sync["Shared sync service"]
    Poll["Polling worker"] -->|"Automatic sync"| Sync
    Sync -->|"Metadata and versioned pages"| Bank
    Bank --> Raw[("bank_db")]
    Sync -->|"Bounded batches"| Rust["Rust processor"]
    Sync -->|"Optional status review"| Model["Local Ollama"]
    Sync -->|"Stage and publish"| Warehouse[("warehouse_db")]
    Web -->|"Read current portfolio"| Warehouse
```

The sync service is Python code shared by the web server and management commands. It runs inside the calling process. Rust runs as a local executable. Only the two Django applications expose project HTTP APIs. The poller runs as a separate process so a slow import can continue independently of a browser connection.

| Part | Responsibility | Implementation |
| --- | --- | --- |
| Source | Accept complete CSV pairs, retain published raw versions and serve pages | [Bank API](external_bank/bank_api/) |
| Transfer | Authenticate to the bank, pin versions, verify pages and stream uploads | [Client](adapter/bank_client.py), [stream](adapter/bank_stream.py), [upload](adapter/bank_upload.py) |
| Normalization | Convert raw strings to canonical values and collect field issues | [Python bridge](adapter/normalizers/rust_processor.py), [Rust](rust_processor/src/) |
| Publication | Coordinate runs, reconcile candidates, replace one portfolio | [Warehouse](adapter/warehouse/) |
| Reporting | Query typed data and compute profiles for authenticated requests | [Queries](adapter/warehouse/reporting.py), [REST](api/warehouse_views.py), [dashboard](api/dashboard/) |

### Technology choices

| Decision | Benefit | Cost |
| --- | --- | --- |
| Django REST Framework and server-rendered templates | Authentication and query code can serve both the API and UI. The dashboard needs no separate build. | A synchronous action occupies a web request until it finishes. |
| Rust command-line processor | The same validation logic runs from Python, the terminal and isolated tests. A process boundary makes failures observable. | Each batch pays process startup and JSON conversion costs. |
| PostgreSQL warehouse | Typed constraints, bulk loading, indexed joins and transactions support validation and reporting in one store. | Staging and replacements consume disk space and write transaction logs. |
| One polling command | A local deployment needs no queue or scheduler service. | A stopped worker cannot discover updates. Long checks delay later portfolios. |

## Isolation and credentials

The two services have separate PostgreSQL databases, owners and API key tables. The adapter receives data through the bank API. Neither service needs the other service's database password to perform an import. The shared PostgreSQL instance is a local convenience and a shared failure domain.

Within each database, a unique constraint limits a tenant to one portfolio per supported loan type. The same account identifier may be used by another tenant or another loan type. Shared tables avoid per-bank schema migrations, connection pools and provisioning. The cost is that query scope becomes a security boundary. Isolation here is implemented by application authorization, scoped queries and relational constraints. There is no claim of PostgreSQL row-level security.

- REST authenticates an active key. The requested bank must match its owner. A bank key cannot substitute for an adapter key. The server chooses the bank credential for the authenticated scope.
- The [dashboard](api/dashboard/access.py) exchanges an adapter key for a session with a 30-minute expiry. It retains a key ID, bank code and server-bound check. It rechecks the active key and ownership on protected requests. Revocation or rotation invalidates access. Forms use CSRF protection. The bank key stays on the server.
- All data reads, profiles, runs, audit history, publication locks and reusable mappings follow the portfolio. A URL parameter, cursor or run ID alone grants no access. Background commands are trusted local operator tools.

### What PostgreSQL stores

| Database | Tables represented by Django models | Lifetime and scope |
| --- | --- | --- |
| Bank | `BankTenant`, `BankAPIKey`, `BankPortfolio` | Source identity and ownership |
| Bank | `SourceSnapshot`, `RawRecord` | A published version holds counts, rate policy and raw rows by kind and row number. Older versions can serve in-progress reads. |
| Warehouse | `Tenant`, `TenantAPIKey`, `Portfolio` | Adapter identity and the six independent destinations |
| Warehouse | `SyncRun`, `StatusReview` | Attempt history, issue summaries and optional category decisions |
| Warehouse | `StagedLoan`, `StagedPayment` | Temporary, typed candidates keyed by run |
| Warehouse | `WarehouseState`, `Loan`, `Payment` | One current version and totals per populated portfolio. Each payment references a published loan. |

The [warehouse models](adapter/warehouse/models.py) keep amounts and rates as decimals and dates as dates. Typed columns support SQL aggregates without reparsing raw JSON. Retail and commercial portfolios share the storage schema. The reporting layer selects only the fields applicable to the current loan type.

### Warehouse relationships

```mermaid
erDiagram
    Tenant ||--o{ TenantAPIKey : authorizes
    Tenant ||--o{ Portfolio : owns
    Portfolio ||--o| WarehouseState : publishes
    Portfolio ||--o{ Loan : contains
    Loan ||--o{ Payment : schedules
    Portfolio ||--o{ SyncRun : records
    SyncRun ||--o{ StagedLoan : stages
    SyncRun ||--o{ StagedPayment : stages
    SyncRun ||--o{ StatusReview : audits
```

The active keys are `(portfolio, loan_account_number)` and `(loan, installment_number)`. Each staging table enforces unique `(run, row_number)`. A loan index begins with run and account. The payment index adds installment number. These support reconciliation without collecting all account IDs in application memory.

### Source columns and target types

Headers map to columns of the same name after normalization, with one exception. A payment's `loan_account_number` resolves to `Payment.loan_id` at publication. Reads recover the account number through that relationship. The source `row_number` identifies staging and issue locations.

| Applies to | Stored type | CSV fields |
| --- | --- | --- |
| Both loan types | Text | `customer_id`, `loan_account_number`, `customer_type`, `loan_status_code`, `installment_frequency` |
| Both loan types | Integer | `days_past_due`, `total_installment_count`, `outstanding_installment_count`, `paid_installment_count`, `grace_period_months`, `internal_rating`, `external_rating` |
| Both loan types | Date | `loan_start_date`, `first_payment_date`, `final_maturity_date`, `loan_closing_date` |
| Both loan types | Decimal | `original_loan_amount`, `outstanding_principal_balance`, `nominal_interest_rate`, `total_interest_amount`, `kkdf_rate`, `kkdf_amount`, `bsmv_rate`, `bsmv_amount` |
| Retail loans | Text | `customer_district_code`, `customer_province_code` |
| Retail loans | Boolean | `insurance_included` |
| Commercial loans | Text | `loan_product_type`, `loan_status_flag`, `customer_region_code`, `sector_code`, `risk_class`, `customer_segment` |
| Commercial loans | Integer | `internal_credit_rating` |
| Commercial loans | Decimal | `default_probability` |
| Both payment plans | Loan reference | `loan_account_number` |
| Both payment plans | Integer | `installment_number` |
| Both payment plans | Date | `actual_payment_date`, `scheduled_payment_date` |
| Both payment plans | Text | `installment_status` |
| Both payment plans | Decimal | `installment_amount`, `principal_component`, `interest_component`, `kkdf_component`, `bsmv_component`, `remaining_principal`, `remaining_interest`, `remaining_kkdf`, `remaining_bsmv` |

The 24 shared loan fields combine with three retail or eight commercial fields. Both payment plans have 14 fields. The source may leave `loan_closing_date`, `internal_rating`, `external_rating` and `actual_payment_date` blank where present. Columns exclusive to the other loan type are omitted from that portfolio's profile. Decimal storage reserves 34 fractional digits for exact conversions within the supported precision.

## How one update reaches the dashboard

1. **Upload.** The bank accepts a UTF-8 semicolon-delimited loan CSV and its payment plan together. A first upload and an update use separate endpoints. The simulator checks file structure, stores raw rows and publishes the source version with counts and a rate unit. Unpublished rows are invisible to readers. The dashboard checks the expected bank version before sending an update. This preflight cannot serialize simultaneous uploads.
2. **Select.** A manual request, operator command or [poller](adapter/polling.py) enters the same [sync service](adapter/warehouse/service.py). A nonblocking PostgreSQL session advisory lock serializes attempts for that portfolio. The service recovers abandoned work, creates a run and verifies the source scope and version under the lock. An older version is rejected. An already published version skips a normal sync.
3. **Fetch.** The adapter requests both datasets over HTTP using one fixed source version. It checks page identity, row order, cursor progress and totals. The default batch is 500 rows. A newer bank upload cannot change which version supplies the remaining pages. Transient GET failures allow up to two retries. Upload POST requests are never automatically retried.
4. **Normalize and stage.** The [pipeline](adapter/bank_pipeline.py) passes batches through the Rust bridge as newline-delimited JSON. A timeout, nonzero exit, malformed output or missing result fails the attempt. The [staging code](adapter/warehouse/staging.py) checks storage types and precision before streaming typed rows to PostgreSQL with `COPY`. Network and model calls stay outside the publication transaction.
5. **Reconcile.** Once both streams are complete, SQL checks staging counts, duplicate account numbers, duplicate installment numbers per account and payment references. Both sides of each lookup are restricted to the same run. A matching account in an older publication or in another bank cannot rescue an orphan payment. A validation-only run stops here.
6. **Publish.** In [one transaction](adapter/warehouse/publish.py), lock the portfolio row, recheck the run, version and counts, delete the old payments then loans for this scope, insert new loans and linked payments, update `WarehouseState` and mark the run successful. PostgreSQL rolls the transaction back if a write fails. Readers never see an intermediate empty portfolio. Cleanup removes staging rows after the attempt.

### Outcomes and recovery

| Result | What it means | Effect on active data |
| --- | --- | --- |
| `CHECKED` | The local operator validated the candidate without `--publish` | Unchanged |
| `SUCCEEDED` | All checks and the publication transaction completed | Replaced for this portfolio only |
| `SKIPPED` | A sync found the active version again | Unchanged. No row download. |
| `FAILED` | A dependency, validation or publication step failed | Previous publication remains available |

For an explicit check use `python manage.py sync_portfolio BANK001 RETAIL`. Add `--expect-version 2 --publish` to publish only if the bank still reports v2 and it passes. Checking records an attempt. For a metadata-only check use `python manage.py poll_banks --once --dry-run`.

The [poller](docs/POLLING.md) checks each portfolio and waits after a sweep. An unchanged version needs no new run. The worker suppresses repeated attempts for a rejected immutable version. A newer version or a deliberate manual attempt permits another check. A transient failure can be retried on a later sweep. A slow portfolio delays the remainder of that sweep.

The advisory lock requires a stable database session. If a process dies, PostgreSQL releases the lock when its connection closes. The next sync holding that lock removes stale staging rows for that portfolio and marks abandoned `RUNNING` attempts as `FAILED` with `INTERRUPTED`. A completed publication survives a crash during cleanup. See [operator notes](docs/WAREHOUSE.md) and [recovery evidence](docs/BENCHMARK_RESULTS.md).

## Field policy

| Input | Decision |
| --- | --- |
| `20240115`, `15.01.2024`, `2024-01-15` | Calendar-checked date `2024-01-15` |
| `18.5%`, `1850 bps`, bare `18.5` with `PERCENT_POINTS`, bare `0.185` with `FRACTION` | Exact decimal rate `0.185` |
| Bare `0.185` with `PERCENT_POINTS` | `0.00185`. The declared source unit resolves ambiguity. |
| Commercial `default_probability` | Bare probability between 0 and 1, independent of the nominal rate convention |
| `K`, `Kapalı`, `Paid` | `CLOSED` for loan status and `PAID` for installment status |
| Empty optional date | Null. An invalid calendar date remains an error. |

Rust checks each field against the selected schema. [Field contract tests](tests/test_field_contract.py) cover 87 field positions across four input schemas, including repeated columns in the two payment plans. [Validation rules](docs/VALIDATION_RULES.md) give the detailed policy.

**Errors block publication.** Missing required values, invalid types, out-of-range values, duplicate keys and `ORPHAN_PAYMENT` are examples. **Warnings remain visible.** Inconsistent installment totals, a principal above the original amount and loans without payments can occur in masked inputs. The adapter reports them without inventing corrected financial values. Warning totals count events, so one row can contribute multiple warnings. The run keeps aggregate counts and up to 24 safe examples per severity, at most three per code and severity.

### Optional status review

Rust runs first. The [review layer](adapter/warehouse/ai_review.py) can handle a single eligible unknown status when explicitly enabled. Only a permitted label enters a field-specific prompt on loopback. Unapproved text is blocked and redacted. The output must be certain and match the field's allowed codes. Rust validates the row again. If review fails, the original unknown status blocks publication. An audit write failure also prevents publication.

Each run can make at most 16 fresh model calls. Repeated labels can reuse the run's result. Cross-run reuse is limited to fresh, mapped model decisions from successful publications in the same portfolio, field and policy. The 24-hour lifetime starts at the original decision. A cache hit does not extend it. The dashboard displays the source label or redaction, assigned code, time and outcome under **Sync history → AI mappings**. A valid code can still have the wrong meaning. See [AI policy and mock tests](docs/AI_NORMALIZATION.md).

## Reading data and profiles

The [warehouse API](docs/WAREHOUSE_API.md) serves the active state and normalized rows. It uses signed keyset cursors bound to the portfolio, dataset and version. A page defaults to 100 rows and allows up to 500. Request the same version when switching between datasets and profiles. The adapter checks publication consistency. Restart reads after a version conflict (HTTP 409).

| Field class | Profile |
| --- | --- |
| All applicable fields | Null count and percentage, using the row count of that dataset. An empty denominator yields null. Zero and false are present. |
| Numeric | Minimum, maximum, mean and population standard deviation over non-null observations |
| Categorical | Distinct non-null count, most frequent value and its count. Ties use deterministic ordering. |
| Identifiers and dates | Missingness only. The profile omits account and customer values. |

PostgreSQL computes the aggregates on demand over the current publication. This avoids a separate profile cache to invalidate, at the cost of repeated query work. A failed attempt has its own history. It does not change the active profile or replace the warnings attached to the last successful version.

## Verification strategy

The [test commands](README.md#tests) run the two Django suites separately, plus Rust unit tests. Field cases exercise the release binary through Python. The bank tests cover snapshot access and uploads. The adapter tests cover authentication, cross-file failures, publication, versioned reads and the dashboard. Automated AI tests replace the model client. The optional local model check uses synthetic statuses.

| Scenario | Observable result |
| --- | --- |
| All three banks loaded | Each key can read its own data. Cross-bank requests return 403 even with a valid key. |
| Both products in one bank | Switching loan type changes the portfolio, records and profile together. |
| 1,000 loans followed by 2,000 | The new active count is exactly 2,000. A repeat sync reports `SKIPPED`. |
| Valid data followed by an orphan payment | Manual sync returns 422. The previous version, counts and profile remain available. |

## Capacity and operational limits

The upload boundary is **200,000,000 bytes per file**. Django can spool large uploads to disk. The adapter streams the multipart body, processes pages in batches and performs cross-file joins in PostgreSQL. The database needs space for raw versions, staging, the existing publication, indexes and transaction logs. Bounded application batches do not bound total database storage.

A [measured run](docs/BENCHMARK_RESULTS.md) used 198,019 loans and 2,376,228 installments. The payment CSV was 200,000,000 bytes and the loan CSV was 27,525,147 bytes. Bank upload took 226.95 s and warehouse sync took 391.01 s. The adapter peaked at 61.47 MiB RSS and the bank at 118.02 MiB. These are separate process measurements for one workload. A 200,000,001-byte payment upload returned HTTP 413 and left the bank version unchanged.

Use the worker for long transfers. A synchronous HTTP caller can time out while work is still running. Inspect history and current state before retrying. This repository targets a local demonstration. A hosted deployment needs HTTPS, secure cookies, debug output disabled, request limits, managed secrets, monitoring and explicit retention policies for snapshots and audit records.
