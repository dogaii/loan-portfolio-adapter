"""Check an interrupted sync in a disposable warehouse using the existing 200 MB fixture."""

import argparse
import multiprocessing as mp
import os
import signal
from contextlib import ExitStack, closing, nullcontext
from datetime import UTC, datetime
from time import monotonic, sleep
from unittest.mock import patch

from adapter.bank_client import BankClientError, BankPage, BankSnapshot
from scripts.benchmark_bank import (
    BANK,
    KIND,
    PAGE,
    active,
    configure,
    note,
    pair_path,
    sync,
)
from scripts.benchmark_postgres import isolated_postgres
from scripts.large_csv import (
    LIMIT,
    LOANS,
    PAYMENTS,
    TERM,
    BenchmarkError,
    checked_rows,
    require,
)

PAUSE_AFTER = 50_000
INTENTIONAL_EXIT = 79


def replay(portfolio, folder, version, groups, before_page=None):
    """Replace only bank transport. Read complete loan groups in strictly ordered pages."""
    from adapter.warehouse import service

    info = BankSnapshot(
        BANK,
        KIND,
        version,
        groups,
        groups * TERM,
        "PERCENT_POINTS",
        datetime(2026, 1, version, tzinfo=UTC),
    )
    with ExitStack() as stack:
        streams = {
            kind: stack.enter_context(closing(checked_rows(folder, filename, LIMIT)))
            for kind, filename in (("LOAN", LOANS), ("PAYMENT", PAYMENTS))
        }
        positions = dict.fromkeys(streams, 0)

        class CsvPages:
            def latest(self, loan_type):
                require(loan_type == KIND, "Unexpected loan type.")
                return info

            def fetch_page(self, snapshot, kind, *, after, limit):
                require(
                    snapshot == info and after == positions[kind] and limit == PAGE,
                    "Unexpected snapshot, cursor or page size.",
                )
                if before_page:
                    before_page(kind, after)
                total = groups if kind == "LOAN" else groups * TERM
                end = min(after + limit, total)
                rows = [
                    {"row_number": i, "data": next(streams[kind])}
                    for i in range(after + 1, end + 1)
                ]
                positions[kind] = end
                return BankPage(
                    BANK, KIND, version, kind, total, end if end < total else None, rows
                )

        def connect(tenant):
            require(tenant == BANK, "Unexpected tenant.")
            return nullcontext(CsvPages())

        with patch.object(service, "BankClient", connect):
            return sync(portfolio)


def worker(db, folder, groups, pipe):
    """Only this disposable child exits abruptly, between committed staging batches."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        configure("warehouse", db)
        from adapter.models import Portfolio

        def pause(kind, after):
            if kind == "LOAN" and after and after % 50_000 == 0:
                note(f"  Staged {after:,} loans")
            if kind == "PAYMENT" and after == PAUSE_AFTER:
                pipe.send("paused")
                if pipe.poll(90) and pipe.recv() == "interrupt":
                    # Skip Python finally blocks to exercise recovery from actual abandoned rows.
                    os._exit(INTENTIONAL_EXIT)
                raise BankClientError("Recovery check cancelled.")

        portfolio = Portfolio.objects.get(tenant_id=BANK, loan_type=KIND)
        result = replay(portfolio, folder, 2, groups, pause)
        pipe.send(
            "ended before interruption " + str(result.status) + " " + ", ".join(result.errors)
        )
    except Exception as exc:  # noqa: BLE001 - redact database details from CLI output
        try:
            pipe.send(type(exc).__name__)
        except (BrokenPipeError, EOFError, OSError):
            pass
    finally:
        pipe.close()


def baseline(portfolio):
    """Compare every column of the small published sample, including IDs and timestamps."""
    from adapter.models import Loan, Payment, WarehouseState
    from adapter.warehouse.reporting import profile_portfolio

    state = WarehouseState.objects.get(portfolio=portfolio)
    require(
        (state.version, state.loan_count, state.payment_count) == (1, 100, 100 * TERM),
        "The original publication changed.",
    )
    loans = Loan.objects.filter(portfolio=portfolio).order_by("pk")
    payments = Payment.objects.filter(loan__portfolio=portfolio).order_by("pk")
    require(loans.count() == 100 and payments.count() == 100 * TERM, "Published counts changed.")
    return (
        state.synced_at,
        state.source_published_at,
        tuple(loans.values_list()),
        tuple(payments.values_list()),
        profile_portfolio(state),
    )


def staged(run):
    from adapter.models import StagedLoan, StagedPayment

    return (
        StagedLoan.objects.filter(run=run).count(),
        StagedPayment.objects.filter(run=run).count(),
    )


def interrupt(db, portfolio, folder, groups, original):
    from adapter.models import SyncRun
    from adapter.warehouse.service import PortfolioBusy

    ctx = mp.get_context("spawn")
    parent, child = ctx.Pipe()
    process = ctx.Process(target=worker, args=(db, folder, groups, child))
    process.start()
    child.close()
    try:
        require(parent.poll(600), "Worker did not reach the interruption point in ten minutes.")
        event = parent.recv()
        require(event == "paused", f"Worker stopped early. {event}")
        run = SyncRun.objects.get(portfolio=portfolio, status="RUNNING", source_version=2)
        require(staged(run) == (groups, PAUSE_AFTER), "Unexpected staged counts.")
        require(
            baseline(portfolio) == original, "Partial data became visible before the interruption."
        )
        note(f"STAGING PASS | {groups:,} loans + {PAUSE_AFTER:,} installments | v1 still visible")
        try:
            replay(portfolio, folder, 3, 200)
        except PortfolioBusy:
            require(SyncRun.objects.count() == 2, "A blocked request created a sync run.")
            note("LOCK PASS | second sync blocked for the same portfolio")
        else:
            raise BenchmarkError("Concurrent sync was allowed.")

        parent.send("interrupt")
        process.join(15)
        require(process.exitcode == INTENTIONAL_EXIT, "The test worker did not exit as expected.")
        run.refresh_from_db()
        require(
            run.status == "RUNNING" and staged(run) == (groups, PAUSE_AFTER),
            "The interrupted run did not leave the expected staged rows.",
        )
        require(baseline(portfolio) == original, "Interrupted run changed v1.")
        note("INTERRUPTION PASS | published rows and all profile fields unchanged")
        return run
    finally:
        parent.close()
        if process.is_alive():
            process.terminate()
            process.join(10)
        if process.is_alive():
            process.kill()
            process.join(10)
        process.close()


def recover(portfolio, folder, groups, abandoned, original):
    from adapter.models import StagedLoan, StagedPayment, SyncRun
    from adapter.warehouse.service import PortfolioBusy

    def read_error(kind, after):
        if kind == "LOAN" and after == 2 * PAGE:
            raise BankClientError("Simulated bank read error after two new pages.")

    # A closed child's socket may take a moment to release the advisory lock.
    deadline = monotonic() + 10
    while True:
        try:
            failed = replay(portfolio, folder, 2, groups, read_error)
            break
        except PortfolioBusy:
            require(monotonic() < deadline, "Portfolio lock was not released.")
            sleep(0.1)

    abandoned.refresh_from_db()
    require(
        abandoned.status == "FAILED"
        and abandoned.errors == {"INTERRUPTED": 1}
        and abandoned.finished_at is not None,
        "Abandoned run was not marked interrupted.",
    )
    require(
        failed.status == "FAILED"
        and failed.errors == {"BANK_READ_FAILED": 1}
        and failed.loan_count == 2 * PAGE,
        "Retry did not reach the planned read failure.",
    )
    require(
        not StagedLoan.objects.exists()
        and not StagedPayment.objects.exists()
        and not SyncRun.objects.filter(status="RUNNING").exists(),
        "Staging or active job left behind.",
    )
    require(baseline(portfolio) == original, "Retry changed v1.")
    note("CLEANUP PASS | INTERRUPTED + BANK_READ_FAILED | staging empty | v1 unchanged")

    published = replay(portfolio, folder, 3, 200)
    require(
        published.status == "SUCCEEDED" and not published.warnings, "Recovery publication failed."
    )
    after = active(portfolio, 3, 200)
    repeat = replay(portfolio, folder, 3, 200)
    require(
        repeat.status == "SKIPPED"
        and repeat.loan_count == repeat.payment_count == 0
        and active(portfolio, 3, 200) == after,
        "Repeat changed the recovered portfolio.",
    )
    note("RETRY PASS | v3 | 200 loans | 2,400 installments | repeat SKIPPED")


def run():
    from adapter.normalizers.rust_processor import RustProcessor
    from django.db import connections

    require(
        not os.environ.get("PGHOSTADDR") and not os.environ.get("PGSERVICE"),
        "Unset PGHOSTADDR and PGSERVICE for this local check.",
    )
    require(os.access(RustProcessor().executable, os.X_OK), "Build the Rust release binary first.")
    folder, meta = pair_path(LIMIT)
    groups = meta["loans"]
    with isolated_postgres() as (dbs, version, space):
        require(space() > 1024**3, "Allow at least 1 GiB free in the temporary database volume.")
        db = dbs["warehouse"]
        note(f"PRIVATE DB | PostgreSQL {version} | local CSV replay | no HTTP upload")
        try:
            configure("warehouse", db)
            from adapter.models import Portfolio, Tenant

            tenant, _ = Tenant.objects.get_or_create(code=BANK)
            portfolio, _ = Portfolio.objects.get_or_create(tenant=tenant, loan_type=KIND)
            first = replay(portfolio, folder, 1, 100)
            require(
                first.status == "SUCCEEDED" and not first.warnings, "Baseline publication failed."
            )
            active(portfolio, 1, 100)
            original = baseline(portfolio)
            note("BASELINE PASS | v1 | 100 loans | 1,200 installments")
            abandoned = interrupt(db, portfolio, folder, groups, original)
            recover(portfolio, folder, groups, abandoned, original)
        finally:
            connections.close_all()
    note("RECOVERY PASS | disposable warehouse stopped")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run", action="store_true", required=True, help="Start a disposable PostgreSQL server."
    )
    parser.parse_args()
    try:
        run()
    except BenchmarkError as exc:
        raise SystemExit(f"STOP | {exc}") from None
    except KeyboardInterrupt:
        raise SystemExit("STOP | cancelled") from None
    except Exception as exc:  # noqa: BLE001 - redact database details from CLI output
        raise SystemExit(f"STOP | {type(exc).__name__} during the recovery check.") from None


if __name__ == "__main__":
    main()
