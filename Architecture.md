# System Architecture

## Overview

The system consists of two independent Django services,
a Rust data processor and a PostgreSQL server.

## Components

### External Bank

Simulates a bank system that receives CSV files and
provides raw financial records through a REST API.

Database: bank_db

### Integration Adapter

Fetches bank data, coordinates normalization and
validation, and manages data warehouse operations.

Database: warehouse_db

### Rust Processor

Responsible for memory-efficient data normalization
and field-level validation.

### Data Warehouse

PostgreSQL-based analytical storage for the latest
valid loan portfolio of each tenant and loan type.

## Planned Data Flow

CSV Upload
-> External Bank API
-> Integration Adapter
-> Rust Processor
-> Validation
-> Data Warehouse
-> REST API and Dashboard

## Design Decisions

- Separate databases and credentials for both services.
- HTTP communication between the services.
- API key authentication.
- Shared warehouse with tenant-scoped data isolation.
- Transaction-based atomic data replacement.
- Incremental processing of large datasets.

## Implementation Status

The development environment, two database connections
and project skeletons are ready. Business functionality
will be implemented in the following milestones.


## Warehouse import and validation

The adapter reads one published version over HTTP, passes bounded pages to
Rust and checks payment references against the candidate loans. The current
portfolio changes only after both files pass validation. See the
[normalization rules](docs/VALIDATION_RULES.md) and
[warehouse design and operator commands](docs/WAREHOUSE.md).

## Optional status review during sync

The shared sync service can wrap the Rust processor for one locked portfolio. The default path has no LLM dependency. With explicit opt-in, a single eligible unknown status can receive a suggestion from local Ollama. A field-specific code check and a second Rust pass precede the existing staging, reconciliation and atomic publication checks. All bank and model calls happen outside the publication transaction.

The adapter records decisions in `StatusReview` under `SyncRun`. Bank and loan type come from the run's portfolio. The history screen applies that same scope from the authenticated session. Audit history includes failed attempts, but only successful publications can supply reusable codes. A 24-hour limit, the model and policy version, the field and the normalized label bound reuse. No cached code bypasses Rust. See [AI normalization](docs/AI_NORMALIZATION.md) for failure handling and privacy.
