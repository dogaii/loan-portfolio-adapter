"""PostgreSQL worker tests. No bank traffic or local credentials are needed."""

from io import StringIO
from unittest.mock import patch

import pytest
from adapter import polling
from adapter.bank_client import BankClientError, BankSnapshot
from adapter.models import Portfolio, SyncRun, Tenant, WarehouseState
from adapter.warehouse.service import PortfolioBusy
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def scope():
    tenant = Tenant.objects.create(code="BANK001")
    return Portfolio.objects.create(tenant=tenant, loan_type="COMMERCIAL")


def summary(portfolio, version=3):
    return BankSnapshot(
        portfolio.tenant_id, portfolio.loan_type, version, 2, 5, "PERCENT_POINTS", timezone.now()
    )


def activate(scope, version):
    WarehouseState.objects.update_or_create(
        portfolio=scope,
        defaults={
            "version": version,
            "loan_count": 2,
            "payment_count": 5,
            "bare_rate_unit": "PERCENT_POINTS",
            "synced_at": timezone.now(),
            "source_published_at": timezone.now(),
        },
    )


@pytest.fixture
def bank(scope):
    with patch.object(polling, "BankClient") as factory:
        client = factory.return_value.__enter__.return_value
        client.latest.return_value = summary(scope)
        yield client


def test_dry_run_has_no_writes_or_downloads(scope, bank):
    output = StringIO()
    with patch.object(polling, "sync_portfolio") as sync:
        call_command("poll_banks", "--once", "--dry-run", stdout=output)
        sync.assert_not_called()
    assert "BANK001 COMMERCIAL v3 | NEW_VERSION" in output.getvalue()
    bank.fetch_page.assert_not_called()
    assert not WarehouseState.objects.exists()
    assert not SyncRun.objects.exists()


@pytest.mark.parametrize("current, expected", [(3, "UNCHANGED"), (4, "STALE_SOURCE")])
def test_current_and_old_versions_are_never_downloaded(scope, bank, current, expected):
    activate(scope, current)
    with patch.object(polling, "sync_portfolio") as sync:
        assert polling.poll_one(scope, dry_run=False).status == expected
        sync.assert_not_called()
    bank.fetch_page.assert_not_called()


def test_new_version_uses_shared_service_once_and_is_pinned(scope, bank):
    activate(scope, 2)
    with patch.object(polling, "sync_portfolio") as sync:
        sync.return_value.status = "SUCCEEDED"
        sync.return_value.pk = 7
        result = polling.poll_one(scope, dry_run=False)
        assert result == polling.PollResult("SUCCEEDED", 3, 7)
        sync.assert_called_once_with(scope, trigger=SyncRun.Trigger.AUTO, expected_version=3)
        activate(scope, 3)
        assert polling.poll_one(scope, dry_run=False).status == "UNCHANGED"
        assert sync.call_count == 1


def test_same_bad_version_waits_but_new_version_is_eligible(scope, bank):
    SyncRun.objects.create(
        portfolio=scope,
        trigger="AUTO",
        source_version=3,
        status="FAILED",
        finished_at=timezone.now(),
        errors={"ORPHAN_PAYMENT": 1},
    )
    with patch.object(polling, "sync_portfolio") as sync:
        assert polling.poll_one(scope, dry_run=False).status == "REJECTED_VERSION"
        sync.assert_not_called()
        bank.latest.return_value = summary(scope, 4)
        assert polling.poll_one(scope, dry_run=True).status == "NEW_VERSION"


def test_transient_failure_is_retried_in_a_later_sweep(scope, bank):
    SyncRun.objects.create(
        portfolio=scope,
        trigger="AUTO",
        source_version=3,
        status="FAILED",
        finished_at=timezone.now(),
        errors={"BANK_READ_FAILED": 1},
    )
    assert polling.poll_one(scope, dry_run=True).status == "NEW_VERSION"


def test_busy_portfolio_does_not_block_worker(scope, bank):
    with patch.object(polling, "sync_portfolio", side_effect=PortfolioBusy()):
        assert polling.poll_one(scope, dry_run=False).status == "BUSY"


def test_version_change_during_transfer_prevents_stale_publication(scope, bank):
    activate(scope, 2)
    with patch("adapter.warehouse.service.BankClient") as locked:
        current = locked.return_value.__enter__.return_value
        current.latest.return_value = summary(scope, 4)
        result = polling.poll_one(scope, dry_run=False)
        current.fetch_page.assert_not_called()
    assert result.status == "FAILED"
    run = SyncRun.objects.get(pk=result.run_id)
    assert run.errors == {"SOURCE_VERSION_CHANGED": 1}
    assert WarehouseState.objects.get(portfolio=scope).version == 2


def test_one_error_does_not_hide_other_tenants_or_expose_details(scope):
    for code in ("BANK001", "BANK002", "BANK003"):
        tenant, _ = Tenant.objects.get_or_create(code=code)
        for kind in ("COMMERCIAL", "RETAIL"):
            Portfolio.objects.get_or_create(tenant=tenant, loan_type=kind)
    ordered = list(Portfolio.objects.order_by("tenant_id", "loan_type"))
    output = StringIO()
    with patch.object(polling, "BankClient") as factory:
        client = factory.return_value.__enter__.return_value
        client.latest.side_effect = [
            BankClientError("private", status_code=403),
            BankClientError("private", status_code=404),
            BankClientError("private", status_code=503),
            RuntimeError("private"),
            summary(ordered[4]),
            summary(ordered[5]),
        ]
        call_command("poll_banks", "--once", "--dry-run", stdout=output)
    assert [c.args[0] for c in factory.call_args_list] == [p.tenant_id for p in ordered]
    assert [c.args[0] for c in client.latest.call_args_list] == [p.loan_type for p in ordered]
    text = output.getvalue()
    assert "private" not in text
    for outcome in ("ACCESS_DENIED", "NO_SNAPSHOT", "BANK_UNAVAILABLE", "UNEXPECTED_ERROR"):
        assert outcome in text
    assert "BANK003 RETAIL v3 | NEW_VERSION" in text
    assert "Checked: 6 portfolios" in text


def test_wrong_portfolio_never_reaches_sync(scope, bank):
    other = Portfolio.objects.create(tenant=scope.tenant, loan_type="RETAIL")
    bank.latest.return_value = summary(other)
    with patch.object(polling, "sync_portfolio") as sync:
        assert polling.poll_one(scope, dry_run=False).status == "WRONG_PORTFOLIO"
        sync.assert_not_called()


def test_interval_and_shutdown_without_real_waiting(scope, bank):
    with patch(
        "adapter.management.commands.poll_banks.sleep", side_effect=[None, KeyboardInterrupt]
    ) as wait:
        call_command("poll_banks", "--dry-run", "--interval", "7", stdout=StringIO())
    assert bank.latest.call_count == 2
    assert [c.args[0] for c in wait.call_args_list] == [7, 7]
    with pytest.raises(CommandError):
        call_command("poll_banks", "--interval", "0", "--once")
