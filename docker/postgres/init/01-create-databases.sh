#!/bin/bash
set -euo pipefail

psql -X -v ON_ERROR_STOP=1 \
    --username "$POSTGRES_USER" \
    --dbname postgres <<'SQL'

\getenv bank_db BANK_DB_NAME
\getenv bank_user BANK_DB_USER
\getenv bank_password BANK_DB_PASSWORD

\getenv warehouse_db WAREHOUSE_DB_NAME
\getenv warehouse_user WAREHOUSE_DB_USER
\getenv warehouse_password WAREHOUSE_DB_PASSWORD

CREATE ROLE :"bank_user" LOGIN PASSWORD :'bank_password';
CREATE DATABASE :"bank_db" OWNER :"bank_user";

CREATE ROLE :"warehouse_user" LOGIN PASSWORD :'warehouse_password';
CREATE DATABASE :"warehouse_db" OWNER :"warehouse_user";

REVOKE ALL ON DATABASE :"bank_db" FROM PUBLIC;
REVOKE ALL ON DATABASE :"warehouse_db" FROM PUBLIC;

SQL
