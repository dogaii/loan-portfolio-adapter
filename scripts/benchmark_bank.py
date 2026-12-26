"""Measure real bank HTTP, adapter and SQL paths in a disposable local environment."""

import argparse
import io
import json
import logging
import multiprocessing as mp
import os
import platform
import re
import resource
import select
import shutil
import signal
import subprocess
import sys
import tempfile
from contextlib import contextmanager, redirect_stdout
from decimal import Decimal
from itertools import islice
from pathlib import Path
from time import perf_counter
from wsgiref.simple_server import WSGIRequestHandler, make_server

from scripts.benchmark_csv import HOME, ROOT, SIZES, note, peak_mib
from scripts.benchmark_postgres import HOST, isolated_postgres
from scripts.large_csv import (
    LIMIT,
    LOANS,
    PAYMENTS,
    TERM,
    BenchmarkError,
    ensure_pair,
    layout,
    require,
    write_pair,
)

BANK = "BANK001"
KIND = "RETAIL"
PAGE = 500
GIB = 1024**3


def configure(role, db):
    """Configure only the current benchmark process, before its first Django connection."""
    require(
        role in ("bank", "warehouse")
        and db["HOST"] == HOST
        and re.fullmatch(role + r"_bootstrap_[0-9a-f]{20}", db["NAME"])
        and db["USER"] == role + "_runner",
        "Refusing a non-benchmark database.",
    )
    if role == "bank":
        sys.path.insert(0, str(ROOT / "external_bank"))
    os.environ["DJANGO_SETTINGS_MODULE"] = (
        "bank_config.settings" if role == "bank" else "config.settings"
    )
    import django
    from django.conf import settings

    require(not settings.configured, "Start the benchmark as a separate Python process.")
    settings.DATABASES = {"default": dict(db)}
    settings.DEBUG = False
    settings.ALLOWED_HOSTS = [HOST]
    settings.DATABASE_ROUTERS = []
    django.setup()
    from django.core.management import call_command
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database(),current_user")
        require(cursor.fetchone() == (db["NAME"], db["USER"]), "Database identity mismatch.")
    call_command("migrate", interactive=False, verbosity=0, stdout=io.StringIO())


def database_size():
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_database_size(current_database())")
        return cursor.fetchone()[0]


class Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        pass


def bank_worker(pipe, db, keydir):
    """Serve the installed bank views using a private database and a fresh credential."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    logging.disable(logging.CRITICAL)
    try:
        configure("bank", db)
        from bank_api.models import BankPortfolio, BankTenant, RawRecord
        from django.core.management import call_command
        from django.core.wsgi import get_wsgi_application
        from django.db import connections

        tenant = BankTenant.objects.get_or_create(code=BANK)[0]
        BankPortfolio.objects.get_or_create(tenant=tenant, loan_type=KIND)
        output = io.StringIO()
        with redirect_stdout(output):
            call_command("create_bank_api_key", BANK, stdout=output)
        key = output.getvalue().strip()
        require(
            key and key.isascii() and key.isprintable() and " " not in key,
            "Unexpected output of create_bank_api_key.",
        )
        keyfile = keydir / (BANK + ".key")
        with keyfile.open("x", encoding="ascii") as f:
            keyfile.chmod(0o600)
            f.write(key)
        app = get_wsgi_application()
        pages = 0

        def serve(env, start_response):
            nonlocal pages

            def status(code, headers, exc_info=None):
                if env["REQUEST_METHOD"] == "POST":
                    note(f"  POST | {env['PATH_INFO']} | HTTP {code.split()[0]}")
                return start_response(code, headers, exc_info)

            if env["PATH_INFO"] == "/bank/api/data":
                pages += 1
                if pages % 500 == 0:
                    note(f"  HTTP | {pages:,} data requests served so far")
            return app(env, status)

        with make_server(HOST, 0, serve, handler_class=Quiet) as server:
            pipe.send(("ready", server.server_port))
            while True:
                ready, _, _ = select.select([server.socket, pipe.fileno()], [], [])
                if pipe.fileno() in ready:
                    if pipe.recv() != "stats":
                        break
                    pipe.send(
                        (
                            "stats",
                            {
                                "raw_rows": RawRecord.objects.count(),
                                "database_bytes": database_size(),
                                "data_requests": pages,
                                "peak_mib": peak_mib(resource.RUSAGE_SELF),
                            },
                        )
                    )
                else:
                    server.handle_request()
        connections.close_all()
    except (BrokenPipeError, EOFError):
        pass
    except Exception as exc:  # noqa: BLE001 - never print credentials from connection failures
        pipe.send(("error", str(exc) if isinstance(exc, BenchmarkError) else type(exc).__name__))
    finally:
        pipe.close()


@contextmanager
def bank_server(db, keydir):
    ctx = mp.get_context("spawn")
    pipe, remote = ctx.Pipe()
    worker = ctx.Process(target=bank_worker, args=(remote, db, keydir))
    worker.start()
    remote.close()

    def receive(kind):
        require(pipe.poll(120), "The temporary bank timed out.")
        status, data = pipe.recv()
        if status == "error":
            raise BenchmarkError(f"Bank setup or query failed: {data}")
        require(status == kind, "Unexpected bank worker reply.")
        return data

    def stats():
        pipe.send("stats")
        return receive("stats")

    try:
        port = receive("ready")
        require(type(port) is int and 0 < port < 65536, "Unexpected bank server address.")
        yield f"http://{HOST}:{port}", stats
    finally:
        pipe.close()
        worker.join(5)
        if worker.is_alive():
            worker.terminate()
            worker.join(5)


def adapter_setup(db, url, keydir):
    # Imports by the CLI may predate the new URL, so set both module bindings.
    os.environ["BANK_API_ORIGIN"] = url
    from adapter import bank_client, bank_upload

    bank_client.BANK_ORIGIN = url
    bank_client.KEY_DIR = keydir
    bank_upload.BANK_ORIGIN = url
    require(
        re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", url)
        and keydir.is_dir()
        and (keydir / (BANK + ".key")).is_file(),
        "Temporary bank connection missing.",
    )
    configure("warehouse", db)
    from adapter.models import Portfolio, Tenant

    tenant = Tenant.objects.get_or_create(code=BANK)[0]
    return Portfolio.objects.get_or_create(tenant=tenant, loan_type=KIND)[0]


def pair_path(target):
    folder = HOME / f"retail_{target}"
    require(folder.is_dir(), "Run python -m scripts.benchmark_csv --run first.")
    meta, created = ensure_pair(folder, target)
    require(
        not created
        and meta["loans"] == layout(target)[0]
        and meta["payments"] == meta["loans"] * TERM,
        "Run the offline CSV check before this measurement.",
    )
    return folder, meta


def send_pair(portfolio, folder, previous):
    from adapter.bank_upload import upload_pair
    from django.core.files import File

    with (folder / LOANS).open("rb") as a, (folder / PAYMENTS).open("rb") as b:
        return upload_pair(
            portfolio,
            expected=str(previous),
            unit="PERCENT_POINTS",
            loans=File(a, name=LOANS),
            payments=File(b, name=PAYMENTS),
        )


def check_pages(snapshot, groups):
    from adapter.bank_client import BankClient

    with BankClient(BANK) as bank:
        require(bank.latest(KIND) == snapshot, "The bank metadata changed after upload.")
        for kind, total in (("LOAN", groups), ("PAYMENT", groups * TERM)):
            for position in (1, total // 2, total):
                page = bank.fetch_page(snapshot, kind, after=position - 1, limit=1)
                require(
                    page.total_count == total and len(page.records) == 1,
                    "Bank page count mismatch.",
                )
                record = page.records[0]
                index = position if kind == "LOAN" else 1 + (position - 1) // TERM
                require(
                    record["row_number"] == position
                    and record["data"]["loan_account_number"] == f"LOAN_{index:06d}",
                    "Unexpected bank record.",
                )
                if kind == "PAYMENT":
                    require(
                        record["data"]["installment_number"] == str((position - 1) % TERM + 1),
                        "Unexpected payment key.",
                    )


def active(portfolio, version, groups):
    from adapter.models import Loan, Payment, StagedLoan, StagedPayment, WarehouseState
    from adapter.warehouse.reporting import profile_portfolio
    from django.db.models import Count

    state = WarehouseState.objects.get(portfolio=portfolio)
    require(
        (state.version, state.loan_count, state.payment_count) == (version, groups, groups * TERM),
        "Active warehouse counts or version differ.",
    )
    require(
        not StagedLoan.objects.exists() and not StagedPayment.objects.exists(),
        "Temporary rows remain after sync.",
    )
    loans = Loan.objects.filter(portfolio=portfolio)
    payments = Payment.objects.filter(loan__portfolio=portfolio)
    require(
        loans.count() == groups
        and payments.count() == groups * TERM
        and not loans.annotate(n=Count("payments")).exclude(n=TERM).exists(),
        "Warehouse ownership or installment count mismatch.",
    )
    report = profile_portfolio(state)
    lfields = report["loans"]["fields"]
    pfields = report["payments"]["fields"]
    require(
        len(lfields) == 27
        and len(pfields) == 14
        and report["loans"]["row_count"] == groups
        and report["payments"]["row_count"] == groups * TERM
        and pfields["actual_payment_date"]["missing_count"] == groups * 9
        and Decimal(str(pfields["actual_payment_date"]["missing_pct"])) == 75
        and Decimal(str(pfields["installment_amount"]["min"])) == 1000
        and Decimal(str(pfields["installment_amount"]["max"])) == 1099,
        "Warehouse profile does not match the synthetic portfolio.",
    )
    return state.synced_at, report


def sync(portfolio):
    from adapter.models import SyncRun
    from adapter.warehouse.service import sync_portfolio

    return sync_portfolio(portfolio, trigger=SyncRun.Trigger.MANUAL, page_size=PAGE)


def rejection_check(portfolio, folder, version, groups, before):
    from adapter.bank_upload import upload_pair
    from django.core.files.uploadedfile import SimpleUploadedFile

    # A real, small, invalid update against the last large valid publication.
    with (folder / LOANS).open("rb") as a, (folder / PAYMENTS).open("rb") as b:
        loan = a.readline() + a.readline()
        other = b.readline() + next(islice(b, TERM, None))
    upload_pair(
        portfolio,
        expected=str(version),
        unit="PERCENT_POINTS",
        loans=SimpleUploadedFile(LOANS, loan, content_type="text/csv"),
        payments=SimpleUploadedFile(PAYMENTS, other, content_type="text/csv"),
    )
    run = sync(portfolio)
    require(
        run.status == "FAILED" and run.errors == {"ORPHAN_PAYMENT": 1},
        "An orphan installment must reject the new candidate.",
    )
    require(
        active(portfolio, version, groups) == before, "The previous profile or version changed."
    )
    note(f"PASS | ORPHAN_PAYMENT | v{version} counts, publication time and profile preserved")


def disk_budget(free, temp_free, input_bytes, previous, target):
    # Estimate from the actual small databases, including staging and indexes.
    # On Docker Desktop a disk image may grow on the same disk as the CSV spool.
    needed = 256 * 1024**2
    if previous:
        total = previous["bank"]["database_bytes"] + previous["warehouse_bytes"]
        needed = max(needed, int(total * target / previous["bytes"] * 1.5))
    require(free > needed, f"Low Docker space. Estimated budget {needed / GIB:.1f} GiB.")
    require(
        temp_free > input_bytes + needed,
        f"Low disk space. Estimated budget {(input_bytes + needed) / GIB:.1f} GiB.",
    )
    return needed


def direct_limit_probe(portfolio, stats, space, small):
    """Measure the bank's own HTTP guard, independently of the adapter form."""
    from adapter.bank_client import BANK_ORIGIN, BankClient
    from adapter.bank_upload import MultipartPair
    from django.core.files import File

    require(re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", BANK_ORIGIN), "Not a private bank URL.")
    disk_budget(space(), shutil.disk_usage(tempfile.gettempdir()).free, 3 * LIMIT, small, LIMIT + 1)
    with tempfile.TemporaryDirectory() as tmp, BankClient(BANK) as bank:
        folder = Path(tmp) / "oversize"
        note("BANK LIMIT | sending a separate 200,000,001-byte payment CSV to the private bank")
        write_pair(folder, LIMIT + 1)
        before = bank.latest(KIND)
        count = stats()["raw_rows"]
        with (folder / LOANS).open("rb") as a, (folder / PAYMENTS).open("rb") as b:
            body = MultipartPair(portfolio, "PERCENT_POINTS", File(a), File(b))
            with bank._http.post(
                BANK_ORIGIN + "/bank/api/update",
                data=body,
                allow_redirects=False,
                timeout=(4, 600),
                headers={"Content-Type": "multipart/form-data; boundary=" + body.boundary},
            ) as reply:
                status = reply.status_code
        unchanged = bank.latest(KIND) == before and stats()["raw_rows"] == count
        ok = status in (400, 413, 422) and unchanged
        note(
            f"BANK LIMIT {'PASS' if ok else 'REVIEW'} | HTTP {status} | bank unchanged {unchanged}"
        )
        return {
            "payment_bytes": LIMIT + 1,
            "http_status": status,
            "source_unchanged": unchanged,
            "rejected": ok,
        }


def benchmark(portfolio, targets, stats, space):
    evidence = []
    raw_before = 0
    for version, target in enumerate(targets, 1):
        folder, meta = pair_path(target)
        groups = meta["loans"]
        free = space()
        budget = disk_budget(
            free,
            shutil.disk_usage(tempfile.gettempdir()).free,
            meta["files"][LOANS]["bytes"] + target,
            evidence[-1] if evidence else None,
            target,
        )
        note(f"UPLOAD | {target:,} payment bytes | free inside Docker {free / GIB:.1f} GiB")
        start = perf_counter()
        snapshot = send_pair(portfolio, folder, version - 1)
        upload_time = perf_counter() - start
        require(
            (snapshot.version, snapshot.loan_count, snapshot.payment_count)
            == (version, groups, TERM * groups),
            "Bank upload receipt mismatch.",
        )
        check_pages(snapshot, groups)
        uploaded = stats()
        require(
            uploaded["raw_rows"] - raw_before == groups * (1 + TERM),
            "Raw database row count mismatch.",
        )
        raw_before = uploaded["raw_rows"]
        note(
            f"BANK PASS | v{version} | {groups:,} loans | {groups * TERM:,} installments | "
            f"upload {upload_time:.2f} s | bank peak {uploaded['peak_mib']} MiB"
        )
        note("SYNC | real bank pages -> Rust -> temporary warehouse")
        start = perf_counter()
        run = sync(portfolio)
        sync_time = perf_counter() - start
        require(
            run.status == "SUCCEEDED"
            and not run.errors
            and run.source_version == version
            and (run.loan_count, run.payment_count) == (groups, groups * TERM),
            "Sync failed or read incomplete data. Codes " + ", ".join(list(run.errors)[:4]),
        )
        start = perf_counter()
        published = active(portfolio, version, groups)
        profile_time = perf_counter() - start
        repeat = sync(portfolio)
        require(
            repeat.status == "SKIPPED" and repeat.loan_count == repeat.payment_count == 0,
            "The unchanged version was not skipped.",
        )
        bank = stats()
        item = {
            "bytes": target,
            "loan_bytes": meta["files"][LOANS]["bytes"],
            "free_docker_bytes_before_upload": free,
            "estimated_disk_budget": budget,
            "version": version,
            "loans": groups,
            "payments": groups * TERM,
            "warnings": sum(run.warnings.values()),
            "upload_seconds": round(upload_time, 3),
            "sync_seconds": round(sync_time, 3),
            "profile_and_check_seconds": round(profile_time, 3),
            "warehouse_bytes": database_size(),
            "bank": bank,
            "bank_after_upload": uploaded,
            "adapter_peak_mib": peak_mib(resource.RUSAGE_SELF),
        }
        evidence.append(item)
        note(
            f"STORAGE | bank {bank['database_bytes'] / 1024**2:.1f} MiB | "
            f"warehouse {item['warehouse_bytes'] / 1024**2:.1f} MiB"
        )
        note(
            f"WAREHOUSE PASS | v{version} | sync {sync_time:.2f} s | profile/checks {profile_time:.2f} s "
            f"| adapter peak {item['adapter_peak_mib']} MiB | bank peak {bank['peak_mib']} MiB "
            f"| warnings {item['warnings']} | repeat SKIPPED"
        )
    rejection_check(portfolio, folder, version, groups, published)
    return evidence


def run(smoke, probe_limit=False):
    import django
    from adapter.normalizers.rust_processor import RustProcessor
    from django.db import connections

    targets = SIZES[:1] if smoke else SIZES
    binary = RustProcessor().executable
    require(
        binary.is_file() and os.access(binary, os.X_OK), "Build the Rust release executable first."
    )
    ignored = subprocess.run(
        ["git", "check-ignore", "-q", "local_data/benchmarks/bank-check.json"],
        cwd=ROOT,
        check=False,
    )
    require(ignored.returncode == 0, "Ensure local_data/ is ignored by Git.")
    require(
        not os.environ.get("PGHOSTADDR") and not os.environ.get("PGSERVICE"),
        "Unset PGHOSTADDR and PGSERVICE for this local run.",
    )
    require(HOME.is_dir() and HOME.resolve() == HOME, "Missing local benchmark directory.")
    for size in targets:
        pair_path(size)
    with isolated_postgres() as (db, version, space), tempfile.TemporaryDirectory() as tmp:
        note(f"PRIVATE DB | PostgreSQL {version} | no Compose volumes")
        keydir = Path(tmp)
        with bank_server(db["bank"], keydir) as (url, stats):
            try:
                portfolio = adapter_setup(db["warehouse"], url, keydir)
                results = benchmark(portfolio, targets, stats, space)
                probe = (
                    direct_limit_probe(portfolio, stats, space, results[0]) if probe_limit else None
                )
            finally:
                connections.close_all()
    report = {
        "scope": "temporary PostgreSQL and bank HTTP",
        "postgres_version_num": version,
        "python": platform.python_version(),
        "platform": platform.system(),
        "django": django.get_version(),
        "machine": platform.machine(),
        "page_size": PAGE,
        "runs": results,
        "orphan_rejected": True,
        "profile_preserved": True,
        "direct_bank_size_test": probe,
    }
    with tempfile.NamedTemporaryFile(
        mode="w", dir=HOME, prefix="bank-", suffix=".json", encoding="utf-8", delete=False
    ) as f:
        json.dump(report, f, indent=2)
        f.write("\n")
    note("Report: " + str(Path(f.name).relative_to(ROOT)))
    if probe is not None and not probe["rejected"]:
        raise BenchmarkError("Review the independent bank size check. Measurements saved.")
    note(("SMOKE" if smoke else "INTEGRATION") + " PASS | demo portfolios untouched")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--smoke", action="store_true", help="Use the 10 MB pair only.")
    modes.add_argument("--run", action="store_true", help="Run 10 MB and 200 MB in order.")
    parser.add_argument(
        "--probe-limit",
        action="store_true",
        help="Also submit one oversized CSV directly to the disposable bank.",
    )
    args = parser.parse_args()
    try:
        run(args.smoke, args.probe_limit)
    except BenchmarkError as exc:
        raise SystemExit(f"STOP | {exc}") from None
    except KeyboardInterrupt:
        raise SystemExit("STOP | cancelled") from None
    except Exception as exc:  # noqa: BLE001 - do not echo DB configuration, URLs or row data
        raise SystemExit(
            f"STOP | {type(exc).__name__} during integration. Do not share keys."
        ) from None


if __name__ == "__main__":
    main()
