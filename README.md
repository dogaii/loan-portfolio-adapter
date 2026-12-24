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
