# TeamSec Financial Data Integration Adapter

A financial data integration system that collects,
normalizes, validates and stores bank loan portfolio data.

## Technology Stack

- Python
- Django
- Django REST Framework
- Rust
- PostgreSQL
- Docker Compose

## Development Setup

1. Create and activate a Python virtual environment.
2. Install dependencies with:

   pip install -r requirements.txt

3. Create a private .env file using .env.example
   and generate unique secret values.

4. Start PostgreSQL:

   docker compose up -d postgres

5. Apply migrations:

   python manage.py migrate
   python external_bank/manage.py migrate

6. Build the Rust processor:

   cargo build --manifest-path rust_processor/Cargo.toml

## Run the Application

Main application:

    python manage.py runserver 8000

External bank service:

    python external_bank/manage.py runserver 8001

Run each service in a separate terminal.

## Run Tests

    pytest -q

## Project Status

Under development. Initial environment setup is complete.

## Database Test Environment

After starting PostgreSQL, create the dedicated test
database user:

    python scripts/setup_test_db.py

Run the automated tests:

    pytest -q

Tests use a separate PostgreSQL database and do not
modify application data.

## External Bank Simulation

The external bank is a separate Django REST Framework service that simulates a bank's loan portfolio system.

### Features

- Supports BANK001, BANK002 and BANK003.
- Supports RETAIL and COMMERCIAL loan portfolios.
- Uses tenant-specific API key authentication.
- Stores raw CSV records in a separate PostgreSQL database.
- Validates CSV structure and encoding.
- Processes CSV records in batches of 1,000.
- Publishes loan and payment files atomically.
- Supports versioned snapshots and cursor-based pagination.
- Preserves previous snapshots when an upload or update fails.

### Running the External Bank

From the project root:

```bash
python external_bank/manage.py runserver 8001
```

### Bank API Endpoints

| Method | Endpoint         | Description                       |
| ------ | ---------------- | --------------------------------- |
| POST   | /bank/api/upload | Upload the initial portfolio      |
| POST   | /bank/api/update | Publish a new portfolio version   |
| GET    | /bank/api/latest | Retrieve latest snapshot metadata |
| GET    | /bank/api/data   | Retrieve paginated raw records    |

All endpoints require the `X-API-Key` header.

Upload and update requests require `tenant_id`, `loan_type`, `loan_file` and `payment_file`.

### Running External Bank Tests

```bash
cd external_bank
python -m pytest -q
cd ..
```

The external bank tests use a dedicated test database to avoid modifying existing bank data.

### Storage Design

The external bank retains historical snapshots so that the integration adapter can retrieve a consistent version during synchronization.

Unlike the external bank, the integration adapter's data warehouse will retain only the latest successfully validated portfolio for each tenant and loan type.

### File Handling

The service enforces a 200 MB per-file upload limit and uses batched database inserts. Full-scale memory and performance benchmarks are planned as part of the acceptance tests.

## Optional local AI for status labels

The adapter runs without an LLM by default. Rust handles known statuses and missing fields. If a row has a single unknown loan or installment status, an opt-in local model can suggest a code. The adapter accepts only a certain answer from the field's enum and asks Rust to validate the row again. An unresolved status blocks publication and preserves the previous portfolio.

**Privacy.** Only a reviewed category label is inserted into the local model's input. The field selects a fixed instruction and output schema. No bank identifier, customer or loan information, amounts, raw rows or API keys go to the model. Unapproved text is blocked and redacted. The adapter uses a loopback address and disables proxies and redirects. The model download requires internet access. Inference does not require an external AI service.

Apply the adapter migration and build the Rust release executable. The automated tests use a mocked LLM and need no model download.

```sh
python manage.py migrate adapter
cargo build --release --locked --manifest-path rust_processor/Cargo.toml
python -m pytest -q tests/test_ai_status.py tests/test_ai_sync.py
```

To try the optional feature, install Ollama. Start a local server if one is not already running.

```sh
OLLAMA_NO_CLOUD=1 OLLAMA_HOST=127.0.0.1:11434 ollama serve
```

In another terminal, from the project root with the virtual environment active, fetch the model once. The synthetic integration check needs local Docker and the postgres:17 image. It creates and removes its own warehouse and uses simulated bank pages.

```sh
OLLAMA_HOST=127.0.0.1:11434 ollama pull qwen3:4b-instruct
python -m scripts.check_ai_sync --run
```

For an existing bank snapshot, start with a check. This example does not replace the published portfolio. It writes a run and any review decisions to the local warehouse.

```sh
TEAMSEC_AI_ENABLED=1 python manage.py sync_portfolio BANK001 RETAIL
```

The check requires a RETAIL snapshot for BANK001. To enable the feature for dashboard syncs, set `TEAMSEC_AI_ENABLED=1` in the adapter server process. Enable the polling worker separately if desired. Leave it unset for the original Rust-only path. Review decisions under **Sync history → AI mappings**. The view also works with the feature switched off. Only a successful publication can seed the 24-hour, portfolio-specific cache. A permitted code can still be semantically wrong. Review unfamiliar bank terminology before enabling automatic publication. See [AI normalization](docs/AI_NORMALIZATION.md) for the full policy.
