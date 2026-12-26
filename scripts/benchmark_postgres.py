"""Private PostgreSQL 17 instance for the benchmark, without using Compose volumes."""

import os
import re
import secrets
import subprocess
import time
from contextlib import contextmanager

import psycopg
from psycopg import sql
from scripts.large_csv import BenchmarkError, require

HOST = "127.0.0.1"
IMAGE = "postgres:17"


def docker(*args, env=None):
    try:
        completed = subprocess.run(
            ["docker", *args], env=env, capture_output=True, text=True, check=False, timeout=60
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BenchmarkError(f"Docker {args[0]} unavailable. Check Docker Desktop.") from exc
    require(
        completed.returncode == 0,
        f"Docker {args[0]} failed. Check Docker Desktop and local postgres:17.",
    )
    return completed.stdout.strip()


def local_port(value):
    match = re.fullmatch(r"127\.0\.0\.1:(\d+)", value)
    require(match and 0 < int(match[1]) < 65536, "Unexpected Docker port mapping.")
    return int(match[1])


def free_bytes(container):
    text = docker("exec", container, "df", "-Pk", "/var/lib/postgresql/data")
    row = text.splitlines()[-1].split() if text.strip() else []
    require(len(row) >= 6 and row[3].isdigit(), "Unable to measure the PostgreSQL volume.")
    return int(row[3]) * 1024


def provision(port, bootstrap, secret):
    """Make two non-admin users on the fresh server and restrict DB access by owner."""
    require(re.fullmatch(r"bootstrap_[0-9a-f]{20}", bootstrap), "Not a benchmark database.")
    for _ in range(60):
        try:
            admin = psycopg.connect(
                host=HOST,
                port=port,
                user="postgres",
                dbname=bootstrap,
                password=secret,
                connect_timeout=3,
                autocommit=True,
            )
            break
        except psycopg.OperationalError:
            time.sleep(0.5)
    else:
        raise BenchmarkError("The private PostgreSQL instance did not become ready.")
    databases = {}
    with admin:
        name, version = admin.execute(
            "SELECT current_database(), current_setting('server_version_num')"
        ).fetchone()
        require(name == bootstrap, "PostgreSQL instance mismatch.")
        for role in ("bank", "warehouse"):
            db = role + "_" + bootstrap
            user = role + "_runner"
            password = secrets.token_hex(24)
            ident = sql.Identifier(user)
            dbid = sql.Identifier(db)
            admin.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(ident, sql.Literal(password))
            )
            admin.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(dbid, ident))
            admin.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(dbid))
            databases[role] = {
                "ENGINE": "django.db.backends.postgresql",
                "NAME": db,
                "USER": user,
                "PASSWORD": password,
                "HOST": HOST,
                "PORT": port,
                "CONN_MAX_AGE": 60,
                "OPTIONS": {"connect_timeout": 5},
            }
    return databases, version


@contextmanager
def isolated_postgres():
    """Never target an existing container. No data path is mounted from the host."""
    # An explicit Docker context takes precedence over DOCKER_HOST.
    endpoint = os.environ.get("DOCKER_HOST")
    if not endpoint or os.environ.get("DOCKER_CONTEXT"):
        endpoint = docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    require(
        endpoint.startswith("unix:///") and "\n" not in endpoint,
        "Use the local Docker Desktop context.",
    )
    tag = secrets.token_hex(10)
    name = "teamsec-benchmark-" + tag
    secret = secrets.token_hex(24)
    bootstrap = "bootstrap_" + tag
    env = {**os.environ, "POSTGRES_PASSWORD": secret, "POSTGRES_DB": bootstrap}
    print(f"Temporary container | {name}", flush=True)
    container = docker(
        "run",
        "--detach",
        "--rm",
        "--pull=never",
        "--name",
        name,
        "--publish",
        "127.0.0.1::5432",
        "--env",
        "POSTGRES_PASSWORD",
        "--env",
        "POSTGRES_DB",
        IMAGE,
        env=env,
    )
    require(re.fullmatch(r"[0-9a-f]{64}", container), "Unexpected Docker container ID.")
    try:
        port = local_port(docker("port", container, "5432/tcp"))
        databases, version = provision(port, bootstrap, secret)
        yield databases, version, lambda: free_bytes(container)
    finally:
        try:
            docker("stop", "--time", "20", container)
        except BenchmarkError:
            # Docker may already have removed an exited --rm container.
            if docker("ps", "--all", "--quiet", "--no-trunc", "--filter", "id=" + container):
                raise BenchmarkError("Check the temporary Docker container " + name) from None
        print("CLEANUP | temporary PostgreSQL container stopped", flush=True)
