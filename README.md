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
