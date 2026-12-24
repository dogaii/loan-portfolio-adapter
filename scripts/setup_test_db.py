import os
from pathlib import Path

import psycopg
from psycopg import sql
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

role = os.environ["TEST_DB_USER"]
password = os.environ["TEST_DB_PASSWORD"]

with psycopg.connect(
    dbname="postgres",
    user="postgres",
    password=os.environ["POSTGRES_PASSWORD"],
    host=os.environ["DB_HOST"],
    port=os.environ["DB_PORT"],
    autocommit=True
) as conn:

    existing = conn.execute(
        "SELECT 1 FROM pg_roles WHERE rolname = %s",
        (role,)
    ).fetchone()

    if not existing:
        conn.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN CREATEDB "
                "NOSUPERUSER NOCREATEROLE PASSWORD {}"
            ).format(
                sql.Identifier(role),
                sql.Literal(password)
            )
        )

        print("Test database user created.")
    else:
        print("Test database user already exists.")