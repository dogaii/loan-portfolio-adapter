"""Look for new immutable bank versions without downloading unchanged rows."""

from dataclasses import dataclass

from django.db import DatabaseError

from .bank_client import BankClient, BankClientError
from .models import Portfolio, SyncRun, WarehouseState
from .warehouse.service import PortfolioBusy, sync_portfolio

# Data validation failures are final for one immutable version. Failures of
# transport, infrastructure and the worker itself may clear on the next sweep.
RETRYABLE = {
    "BANK_READ_FAILED",
    "DATABASE_FAILED",
    "INTERRUPTED",
    "PIPELINE_FAILED",
    "PROCESSOR_FAILED",
    "PUBLICATION_CONFLICT",
    "SOURCE_VERSION_CHANGED",
    "UNEXPECTED_FAILURE",
}


@dataclass(frozen=True)
class PollResult:
    status: str
    version: int | None = None
    run_id: int | None = None


def was_rejected(portfolio, version):
    last = (
        SyncRun.objects.filter(
            portfolio=portfolio,
            source_version=version,
            status=SyncRun.Status.FAILED,
        )
        .exclude(trigger=SyncRun.Trigger.CHECK)
        .order_by("-started_at", "-pk")
        .values_list("errors", flat=True)
        .first()
    )
    return bool(last and not RETRYABLE.intersection(last))


def poll_one(portfolio: Portfolio, *, dry_run: bool) -> PollResult:
    """Check one portfolio. A dry run never opens a SyncRun or writes state."""
    try:
        with BankClient(portfolio.tenant_id) as bank:
            snapshot = bank.latest(portfolio.loan_type)
    except BankClientError as error:
        if error.status_code == 404:
            return PollResult("NO_SNAPSHOT")
        if error.status_code in (401, 403):
            return PollResult("ACCESS_DENIED")
        return PollResult("BANK_UNAVAILABLE")

    if (snapshot.tenant_id, snapshot.loan_type) != (portfolio.tenant_id, portfolio.loan_type):
        return PollResult("WRONG_PORTFOLIO")

    version = snapshot.version
    current = (
        WarehouseState.objects.filter(portfolio=portfolio)
        .values_list("version", flat=True)
        .first()
    )
    if current is not None and current == version:
        return PollResult("UNCHANGED", version)
    if current is not None and current > version:
        return PollResult("STALE_SOURCE", version)
    if was_rejected(portfolio, version):
        return PollResult("REJECTED_VERSION", version)
    if dry_run:
        return PollResult("NEW_VERSION", version)

    # The normal service takes the portfolio lock and checks the source again.
    # If a newer version arrived, the next sweep will select it explicitly.
    try:
        run = sync_portfolio(portfolio, trigger=SyncRun.Trigger.AUTO, expected_version=version)
    except PortfolioBusy:
        return PollResult("BUSY", version)
    return PollResult(run.status, version, run.pk)


def poll_all(*, dry_run: bool):
    """An issue with one tenant must not suppress later portfolios."""
    portfolios = Portfolio.objects.order_by("tenant_id", "loan_type")
    for portfolio in portfolios:
        try:
            result = poll_one(portfolio, dry_run=dry_run)
        except DatabaseError:
            result = PollResult("DATABASE_ERROR")
        except Exception:
            # Credentials and input values may occur in third-party exceptions.
            result = PollResult("UNEXPECTED_ERROR")
        yield portfolio, result
