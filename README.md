# TeamSec · Loan portfolio adapter

Two Django services exchange versioned loan and payment data over HTTP. Rust normalizes each batch. PostgreSQL publishes a replacement only when the **whole portfolio** passes validation. A rejected upload can be inspected while the last valid data stays available.

| Start here | What you can do |
| --- | --- |
| [Local setup](#local-setup) | Start from a fresh checkout with no private data |
| [Demo](#demo) | Replace 1,000 loans with 2,000 and check the totals |
| [REST examples](#rest-examples) | Trigger a sync, read records and inspect the field profile |
| [Tests](#tests) | Run both Django suites, Rust tests and optional benchmarks |
| [Architecture](Architecture.md) | Trace one update, the locks, the data model and failure handling |

## Tenant isolation

One PostgreSQL server hosts two databases. The bank simulator owns `bank_db`. The adapter owns `warehouse_db` and reads the bank only through HTTP. Each service has its own database login and set of API keys.

The warehouse uses **shared tables with a portfolio per (tenant, loan type)**. Three tenants (`BANK001`, `BANK002`, `BANK003`) each have `RETAIL` and `COMMERCIAL` portfolios. This keeps one schema and migration path for all six portfolios. The trade-off is that every query, cache lookup and update must stay in scope. The authenticated key identifies the bank. A conflicting `tenant_id` is refused. The selected loan type narrows the operation to one portfolio. [Isolation and failure handling](Architecture.md#isolation-and-credentials) explains the controls and their limits.

## Local setup

The reference run used macOS on Apple Silicon, Python 3.14.5, Rust and Cargo 1.93.0, Docker Compose and PostgreSQL 17. Use Bash or Zsh. Start Docker and open a terminal at the repository root. The commands below assume a **fresh checkout and a new local database volume**. For a configured checkout, reuse your environment, databases and keys and go to [Run the services](#run-the-services).

### 1. Install dependencies

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip check
cargo build --release --locked --manifest-path rust_processor/Cargo.toml
```

Django serves the templates, CSS and JavaScript. There is no frontend build. The standard sync and test paths work without Ollama. Rebuild the release binary after editing Rust.

### 2. Configure the local environment

Generate a different random value for each secret. This reads the tracked example and refuses to overwrite `.env`. Keep the resulting file private. The database host is `127.0.0.1` and port `5433` maps to PostgreSQL port `5432` in Docker.

```sh
(
  umask 077
  python - <<'PY'
from pathlib import Path
from secrets import token_hex
import re

values = {
    "DB_HOST": "127.0.0.1", "DB_PORT": "5433",
    "BANK_DB_NAME": "bank_db", "BANK_DB_USER": "bank_user",
    "WAREHOUSE_DB_NAME": "warehouse_db", "WAREHOUSE_DB_USER": "warehouse_user",
    "TEST_DB_USER": "warehouse_test_user",
}
for name in ("DJANGO_SECRET_KEY", "BANK_DJANGO_SECRET_KEY", "POSTGRES_PASSWORD",
             "WAREHOUSE_DB_PASSWORD", "BANK_DB_PASSWORD", "TEST_DB_PASSWORD"):
    values[name] = token_hex(32)
template = Path(".env.example").read_text(encoding="utf-8-sig")
names = re.findall(r"(?m)^[ \t]*(?:export[ \t]+)?([A-Z][A-Z0-9_]*)[ \t]*=", template)
if set(names) != set(values) or len(names) != len(values):
    raise SystemExit("Environment template changed. Review .env.example first.")
with Path(".env").open("x", encoding="utf-8") as output:
    for name in names:
        print(f"{name}={values[name]}", file=output)
PY
)
```

### 3. Start PostgreSQL and prepare both databases

```sh
docker compose up -d postgres
docker compose exec -T postgres pg_isready -h 127.0.0.1 -U postgres -d postgres
```

Wait for `accepting connections` and for the initialization script to finish. If the server is still starting, repeat the readiness check. The [database initializer](docker/postgres/init/01-create-databases.sh) runs only on a fresh volume. Editing `.env` later cannot reset passwords in an existing volume.

```sh
python manage.py migrate
python external_bank/manage.py migrate
python manage.py seed_tenants
python external_bank/manage.py seed_bank
python scripts/setup_test_db.py
```

The seed commands prepare the banks and portfolios. The last command prepares the test database user. Use the separate test credentials for tests.

### 4. Generate local API keys once

Run this once on a new installation. The subshell keeps permissions private and prevents overwriting existing keys. If interrupted, check which files were created before resuming. Empty key files cannot authenticate.

```sh
(
  set -e
  set -C
  umask 077
  mkdir -p local_data/api_keys local_data/bank_api_keys
  for bank in BANK001 BANK002 BANK003; do
    python manage.py create_api_key "$bank" > "local_data/api_keys/$bank.key"
    test -s "local_data/api_keys/$bank.key"
    python external_bank/manage.py create_bank_api_key "$bank" > "local_data/bank_api_keys/$bank.key"
    test -s "local_data/bank_api_keys/$bank.key"
  done
)
```

Use `local_data/api_keys/` for the adapter API and dashboard. The adapter uses `local_data/bank_api_keys/` to talk to the simulator. Keep `.env`, keys, CSVs and benchmark outputs out of Git. Never put keys in URLs, screenshots or logs.

## Run the services

Start each process in its own terminal at the project root. Run `source .venv/bin/activate` in each new terminal. For later sessions, start PostgreSQL with `docker compose up -d postgres` first.

| Process | Command | Purpose |
| --- | --- | --- |
| Bank | `python external_bank/manage.py runserver 127.0.0.1:8001` | Store raw snapshots and serve pages |
| Adapter | `python manage.py runserver 127.0.0.1:8000` | Serve the dashboard and REST API |
| Polling worker | `python manage.py poll_banks --interval 30` | Check all six portfolios, then wait 30 seconds and repeat |

The bank client defaults to `http://127.0.0.1:8001`. Only set `BANK_API_ORIGIN` in the adapter or worker process if you deliberately move the bank to another trusted address.

The worker runs independently. For a manual walkthrough, leave it stopped until after the demo. `python manage.py poll_banks --once --dry-run` checks metadata only. Omit `--dry-run` to perform one real sweep. See [automatic polling](docs/POLLING.md). Stop foreground processes with Ctrl+C. `docker compose stop postgres` keeps the local data.

## Demo

Use a **fresh, empty BANK001 Retail portfolio**. Do not use a portfolio whose active data you want to keep. Generating these synthetic files only writes to two new local folders. Reuse the folders on a second run. Both files use UTF-8 with semicolon delimiters.

```sh
python - <<'PY'
from pathlib import Path
from scripts.large_csv import layout, write_pair

for rows, payment_bytes in ((1000, 1_010_500), (2000, 2_020_500)):
    assert layout(payment_bytes)[0] == rows
    folder = Path("local_data") / f"retail_{rows}"
    write_pair(folder, payment_bytes)
    print(folder)
PY
```

1. Open [the dashboard](http://127.0.0.1:8000/dashboard/). On macOS, copy the adapter key with `pbcopy < local_data/api_keys/BANK001.key`, paste it into the login form and clear the clipboard with `pbcopy < /dev/null`.
2. Select **Retail → Upload CSV**. From `local_data/retail_1000/`, select `retail_credit.csv` and `retail_payment_plan.csv`. Use **Percentage points**, confirm the bank and submit both files. Upload creates a bank version.
3. Click **Sync**. The overview should show **1,000 loans and 12,000 installments**. Check **Records**, **Field profile** and **Data health**.
4. Repeat the upload with the files from `local_data/retail_2000/` and sync again. Expect **2,000 loans and 24,000 installments**. Sync once more. **Sync history** should show `SKIPPED` for the same version.
5. Switch to **Commercial**, then sign out and sign in with the BANK002 adapter key. Neither portfolio should show the BANK001 Retail rows. See the [dashboard guide](docs/DASHBOARD.md).

With supplied data, pair `retail_credit_masked.csv` with `retail_payment_plan_masked.csv` or the corresponding `commercial_` files. Preserve the original headers. For a bare `0.185` select **Fraction** if the source means 18.5%. With **Percentage points** the stored rate would be `0.00185`. Masked values can break arithmetic relationships. Such warnings stay visible even after a successful import. See [validation rules](docs/VALIDATION_RULES.md).

## REST examples

These are adapter endpoints on port 8000. Use `X-API-Key` on every API request. Paths have no trailing slash. From the project root, after the demo, run the following example. The POST can replace the active data if the bank has a newer valid version. For read-only use, omit the POST and its print statement.

```sh
python - <<'PY'
from pathlib import Path
import requests

scope = {"tenant_id": "BANK001", "loan_type": "RETAIL"}
base = "http://127.0.0.1:8000/api/"
with requests.Session() as api:
    api.trust_env = False
    api.headers["X-API-Key"] = Path("local_data/api_keys/BANK001.key").read_text().strip()

    def call(method, route, **kwargs):
        response = api.request(method, base + route, timeout=(3, 120),
                               allow_redirects=False, **kwargs)
        response.raise_for_status()
        return response.json()

    print(call("POST", "sync", json=scope)["status"])
    page = call("GET", "data", params={**scope, "kind": "LOAN", "limit": 2})
    print(page["version"], page["loan_count"], page["payment_count"])
    profile = call("GET", "profiling", params={**scope, "version": page["version"]})
    print(profile["loans"]["fields"]["original_loan_amount"])
PY
```

| Adapter route | What to send or expect |
| --- | --- |
| `POST /api/sync` | JSON with `tenant_id` and `loan_type`. Returns the run status and active totals. |
| `GET /api/data` | Both scope parameters plus `kind=LOAN` or `kind=PAYMENT`. Send `next_cursor` back as `after` until null. |
| `GET /api/profiling` | Both scope parameters. Use the same `version` as the data page to avoid mixing publications. |
| `GET /api/sync-runs` | Both scope parameters. Add `run_id` for a single attempt and issue examples. |

In a fresh demo with the worker stopped and both versions already synced, the first two lines should read `SKIPPED` and `2 2000 24000`. The last line describes the original loan amount.

A bad key returns 401. A different bank returns 403. On a stale read (409), restart from the first page. Validation failure (422) preserves the published portfolio. After a sync timeout, inspect history before retrying. See [response fields and errors](docs/WAREHOUSE_API.md).

The simulator on port 8001 expects the matching **bank** key. Send `POST /bank/api/upload` for a first pair or `POST /bank/api/update` for a replacement. Both use multipart fields `tenant_id`, `loan_type`, `bare_rate_unit`, `loan_file` and `payment_file`. Read `GET /bank/api/latest` with the two scope parameters. Pin that version on `GET /bank/api/data` with `kind`, `limit` and the previous numeric cursor in `after` for later pages.

## Tests

Run these in the activated environment with PostgreSQL available, the test role prepared and the release binary built. The two Python suites use separate Django settings. Model calls are mocked in automated tests.

```sh
python manage.py check
python external_bank/manage.py check
python -m pytest -q tests
(cd external_bank && python -m pytest -q tests)
cargo test --locked --manifest-path rust_processor/Cargo.toml
```

For the focused schema check, run `python -m pytest -q tests/test_field_contract.py`. Its 12 tests exercise 453 cases across the four CSV schemas using the Rust release executable.

### Optional benchmarks

The [offline benchmark](docs/LARGE_FILES.md) generates synthetic inputs in `local_data/`. Run the offline command first and keep its two generated file pairs. The integration and recovery checks reuse those files and require a local Docker engine with the PostgreSQL 17 image. The full run needs several GiB of free space and can take more than ten minutes.

| Command | Scope |
| --- | --- |
| `python -m scripts.benchmark_csv --run` | CSV and Rust validation, no bank writes |
| `python -m scripts.benchmark_bank --smoke` | Smaller integration check using disposable PostgreSQL |
| `python -m scripts.benchmark_bank --run --probe-limit` | Full import and replacement, rejected candidate and oversized file |
| `python -m scripts.check_recovery --run` | Interrupted import and cleanup in a disposable warehouse |

The [reference run](docs/BENCHMARK_RESULTS.md) published 198,019 loans and 2,376,228 installments using a 200,000,000-byte payment file plus a separate loan file. Adapter peak RSS was 61.47 MiB. One extra byte returned HTTP 413 at the bank. Memory and elapsed time vary by workload and hardware.

## Optional local status mapping

The default is Rust only. An opt-in local Ollama model (`qwen3:4b-instruct`) can interpret a single eligible unknown status. **The category label is the only CSV value sent to the model.** A label is sufficient to classify a status. Sending customer details, amounts or entire rows would expose unnecessary financial data. A fixed prompt and a reviewed vocabulary limit what the input can contain.

To try it, follow [local setup and checks](docs/AI_NORMALIZATION.md), then run `TEAMSEC_AI_ENABLED=1 python manage.py sync_portfolio BANK001 RETAIL` on an existing snapshot. This check writes a run and any decisions without replacing the portfolio. To enable web or automatic sync, set the flag separately on the relevant server or worker process. Inspect **Sync history → AI mappings**. An uncertain, invalid or unavailable model leaves the unknown category as a blocking error. The demo above uses known labels and needs no model.
