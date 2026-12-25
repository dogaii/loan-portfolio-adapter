"""Replace exactly one portfolio. Only metadata supplies SQL identifiers."""

from django.db import connection, transaction
from django.utils import timezone

from ..models import Portfolio
from .models import Loan, Payment, StagedLoan, StagedPayment, SyncRun, WarehouseState
from .staging import LOAN_COLUMNS, PAYMENT_COLUMNS


class PublicationError(RuntimeError):
    """The selected version cannot safely replace the active portfolio."""


def _table(model):
    return connection.ops.quote_name(model._meta.db_table)


def _columns(names, alias=""):
    return ", ".join(alias + connection.ops.quote_name(name) for name in names)


def _replace_rows(run):
    loan, payment = _table(Loan), _table(Payment)
    staged_loan, staged_payment = _table(StagedLoan), _table(StagedPayment)
    # Set-based SQL avoids collecting the previous portfolio into a Django
    # cascade operation and avoids one insert for each installment.
    with connection.cursor() as cursor:
        cursor.execute(
            f"DELETE FROM {payment} AS p USING {loan} AS l "
            "WHERE p.loan_id = l.id AND l.portfolio_id = %s",
            [run.portfolio_id],
        )
        cursor.execute(f"DELETE FROM {loan} WHERE portfolio_id = %s", [run.portfolio_id])
        fields = _columns(LOAN_COLUMNS)
        cursor.execute(
            f"INSERT INTO {loan} (portfolio_id, {fields}) "
            f"SELECT %s, {fields} FROM {staged_loan} WHERE run_id = %s",
            [run.portfolio_id, run.pk],
        )
        if cursor.rowcount != run.loan_count:
            raise PublicationError("Loan count changed.")
        cursor.execute(
            f"INSERT INTO {payment} (loan_id, {_columns(PAYMENT_COLUMNS)}) "
            f"SELECT l.id, {_columns(PAYMENT_COLUMNS, 'p.')} "
            f"FROM {staged_payment} p JOIN {loan} l "
            "ON l.portfolio_id = %s AND l.loan_account_number = p.loan_account_number "
            "WHERE p.run_id = %s",
            [run.portfolio_id, run.pk],
        )
        if cursor.rowcount != run.payment_count:
            raise PublicationError("Payment count changed.")


def finish(run, status):
    run.status = status
    run.finished_at = timezone.now()
    run.save(
        update_fields=[
            "status",
            "finished_at",
            "source_version",
            "loan_count",
            "payment_count",
            "errors",
            "warnings",
            "examples",
        ]
    )


@transaction.atomic
def publish(run, snapshot):
    """Commit data, active version and success together after all network calls."""
    portfolio = Portfolio.objects.select_for_update().get(pk=run.portfolio_id)
    current = WarehouseState.objects.filter(portfolio=portfolio).first()
    if (
        run.errors
        or run.trigger not in (SyncRun.Trigger.MANUAL, SyncRun.Trigger.AUTO)
        or run.status != SyncRun.Status.RUNNING
        or run.source_version != snapshot.version
        or portfolio.tenant_id != snapshot.tenant_id
        or portfolio.loan_type != snapshot.loan_type
        or not run.loan_count
        or (run.loan_count, run.payment_count) != (snapshot.loan_count, snapshot.payment_count)
        or (current and current.version >= snapshot.version)
        or not SyncRun.objects.select_for_update()
        .filter(
            pk=run.pk,
            portfolio=portfolio,
            status=SyncRun.Status.RUNNING,
            source_version=snapshot.version,
        )
        .exists()
    ):
        raise PublicationError("The run is no longer eligible for publication.")
    _replace_rows(run)
    WarehouseState.objects.update_or_create(
        portfolio=portfolio,
        defaults={
            "version": snapshot.version,
            "source_published_at": snapshot.published_at,
            "synced_at": timezone.now(),
            "bare_rate_unit": snapshot.bare_rate_unit,
            "loan_count": run.loan_count,
            "payment_count": run.payment_count,
        },
    )
    finish(run, SyncRun.Status.SUCCEEDED)
