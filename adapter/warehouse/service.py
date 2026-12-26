"""Shared entry point for a check, a manual sync or a future poller."""

from contextlib import contextmanager

from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from ..bank_client import BankClient, BankClientError
from ..bank_pipeline import PipelineError
from ..models import Portfolio
from ..normalizers.rust_processor import RustProcessor, RustProcessorError
from .ai_review import processor_for_sync
from .models import StagedLoan, StagedPayment, SyncRun, WarehouseState
from .publish import PublicationError, finish, publish
from .staging import Findings, reconcile, stage_rows


class PortfolioBusy(RuntimeError):
    pass


@contextmanager
def portfolio_lock(portfolio_id):
    """A PostgreSQL session lock covers the HTTP reads without a long transaction."""
    key = [783421, portfolio_id]
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s, %s)", key)
        acquired = cursor.fetchone()[0]
    if not acquired:
        raise PortfolioBusy("This portfolio is already being processed.")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s, %s)", key)


def _clean(portfolio_id):
    # The caller holds this portfolio's lock. Also sweep leftovers from a crash
    # between publication and cleanup. Never delete another portfolio's rows.
    runs = SyncRun.objects.filter(portfolio_id=portfolio_id)
    with transaction.atomic():
        StagedPayment.objects.filter(run__in=runs).delete()
        StagedLoan.objects.filter(run__in=runs).delete()
        runs.filter(status=SyncRun.Status.RUNNING).update(
            status=SyncRun.Status.FAILED,
            finished_at=timezone.now(),
            errors={"INTERRUPTED": 1},
        )


def _process(run, findings, page_size, expected_version):
    portfolio = run.portfolio
    with BankClient(portfolio.tenant_id) as bank:
        snapshot = bank.latest(portfolio.loan_type)
        if (snapshot.tenant_id, snapshot.loan_type) != (portfolio.tenant_id, portfolio.loan_type):
            findings.add("ERROR", "PORTFOLIO_MISMATCH")
            return
        run.source_version = snapshot.version
        run.save(update_fields=["source_version"])
        if expected_version is not None and snapshot.version != expected_version:
            findings.add("ERROR", "SOURCE_VERSION_CHANGED")
            return
        current = WarehouseState.objects.filter(portfolio=portfolio).first()
        if current and snapshot.version < current.version:
            findings.add("ERROR", "STALE_VERSION")
            return
        if (
            current
            and current.version == snapshot.version
            and run.trigger != SyncRun.Trigger.CHECK
        ):
            finish(run, SyncRun.Status.SKIPPED)
            return
        if snapshot.loan_count == 0:
            findings.add("ERROR", "EMPTY_LOANS")
            return
        processor = processor_for_sync(run, RustProcessor())
        stage_rows(run, bank, snapshot, processor, findings, page_size)

    # An incomplete staging set could create misleading orphan reports.
    if run.errors:
        return
    reconcile(run, findings)
    if run.errors:
        return
    if run.trigger == SyncRun.Trigger.CHECK:
        finish(run, SyncRun.Status.CHECKED)
    else:
        publish(run, snapshot)


def sync_portfolio(
    portfolio, *, trigger=SyncRun.Trigger.CHECK, page_size=500, expected_version=None
):
    """Use a Portfolio resolved for the authenticated tenant by the caller."""
    if trigger not in SyncRun.Trigger.values:
        raise ValueError("Invalid trigger.")
    if type(page_size) is not int or not 1 <= page_size <= 1000:
        raise ValueError("Invalid page size.")
    if expected_version is not None and (
        type(expected_version) is not int or expected_version < 1
    ):
        raise ValueError("Invalid source version.")
    if connection.vendor != "postgresql":
        raise RuntimeError("This warehouse requires PostgreSQL.")
    # Do not trust a mutated instance or use a tenant supplied by the bank.
    portfolio = Portfolio.objects.get(
        pk=portfolio.pk, tenant_id=portfolio.tenant_id, loan_type=portfolio.loan_type
    )
    with portfolio_lock(portfolio.pk):
        _clean(portfolio.pk)
        run = SyncRun.objects.create(portfolio=portfolio, trigger=trigger)
        findings = Findings(run)
        try:
            _process(run, findings, page_size, expected_version)
        except BankClientError as error:
            # A missing first snapshot is different from a missing data page.
            empty = error.status_code == 404 and run.source_version is None
            findings.add("ERROR", "NO_SNAPSHOT" if empty else "BANK_READ_FAILED")
        except (RustProcessorError, OSError):
            findings.add("ERROR", "PROCESSOR_FAILED")
        except PipelineError:
            findings.add("ERROR", "PIPELINE_FAILED")
        except PublicationError:
            findings.add("ERROR", "PUBLICATION_CONFLICT")
        except DatabaseError:
            findings.add("ERROR", "DATABASE_FAILED")
        except Exception:
            findings.add("ERROR", "UNEXPECTED_FAILURE")
            raise
        finally:
            # If the DB connection disappears, the next lock owner recovers
            # this run and clears its staging area.
            if run.errors:
                finish(run, SyncRun.Status.FAILED)
            StagedPayment.objects.filter(run=run).delete()
            StagedLoan.objects.filter(run=run).delete()
        return run
