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
