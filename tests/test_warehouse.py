"""Run on Django's disposable PostgreSQL test DB. No bank or release binary required."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, connections
from django.utils import timezone

from adapter.bank_client import BankClientError, BankPage, BankSnapshot
from adapter.models import (
    Loan,
    Payment,
    Portfolio,
    StagedLoan,
    StagedPayment,
    SyncRun,
    Tenant,
    WarehouseState,
)
from adapter.normalizers.rust_processor import RustProcessorError
from adapter.warehouse import service
from adapter.warehouse.service import PortfolioBusy, portfolio_lock, sync_portfolio

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def portfolio():
    tenant = Tenant.objects.create(code="BANK001")
    return Portfolio.objects.create(tenant=tenant, loan_type="COMMERCIAL")


def loan(account="001", kind="COMMERCIAL"):
    row = {
        "loan_account_number": account,
        "customer_type": "T",
        "customer_id": "DEMO_CUSTOMER",
        "loan_status_code": "ACTIVE",
        "days_past_due": 0,
        "final_maturity_date": "2026-03-15",
        "total_installment_count": 1,
        "outstanding_installment_count": 1,
        "paid_installment_count": 0,
        "first_payment_date": "2026-03-15",
        "original_loan_amount": "123456789.123456789012345678",
        "outstanding_principal_balance": "100.01",
        "nominal_interest_rate": "0.185",
        "total_interest_amount": "10",
        "kkdf_rate": "0",
        "kkdf_amount": "0",
        "bsmv_rate": "0.05",
        "bsmv_amount": "0.50",
        "grace_period_months": 0,
        "installment_frequency": "1",
        "loan_start_date": "2025-03-15",
        "loan_closing_date": None,
        "internal_rating": 0,
        "external_rating": None,
    }
    if kind == "RETAIL":
        row.update(
            insurance_included=False, customer_district_code="01", customer_province_code="002"
        )
    else:
        row.update(
            loan_product_type="4",
            loan_status_flag="A",
            customer_region_code="REGION_1",
            sector_code="04",
            internal_credit_rating=3,
            default_probability="0.0217",
            risk_class="1",
            customer_segment="1",
        )
    return row


def payment(account="001", number=1):
    return {
        "loan_account_number": account,
        "installment_number": number,
        "actual_payment_date": None,
        "scheduled_payment_date": "2026-03-15",
        "installment_amount": "110.50",
        "principal_component": "100",
        "interest_component": "10",
        "kkdf_component": "0",
        "bsmv_component": "0.50",
        "installment_status": "OPEN",
        "remaining_principal": "0",
        "remaining_interest": "0",
        "remaining_kkdf": "0",
        "remaining_bsmv": "0",
    }


@contextmanager
def fake_source(portfolio, version, loans, payments):
    """Replace only transport and Rust. Keep pagination and all storage code."""
    data = {"LOAN": loans, "PAYMENT": payments}
    snapshot = BankSnapshot(
        portfolio.tenant_id,
        portfolio.loan_type,
        version,
        len(loans),
        len(payments),
        "PERCENT_POINTS",
        timezone.now(),
    )

    def fetch(info, kind, *, after, limit):
        assert info == snapshot
        records = data[kind]
        end = min(len(records), after + limit)
        return BankPage(
            info.tenant_id,
            info.loan_type,
            info.version,
            kind,
            len(records),
            end if end < len(records) else None,
            [{"row_number": i + 1, "data": records[i]} for i in range(after, end)],
        )

    def process(rows):
        return [
            {"row_number": row["row_number"], "status": "VALID", "data": row["data"]}
            for row in rows
        ]

    with (
        patch.object(service, "BankClient") as factory,
        patch.object(service, "RustProcessor") as rust,
    ):
        bank = factory.return_value.__enter__.return_value
        bank.latest.return_value = snapshot
        bank.fetch_page.side_effect = fetch
        processor = rust.return_value
        processor.process_batch.side_effect = process
        yield bank, processor


def load(portfolio, version=1, loans=None, payments=None, *, trigger="MANUAL", size=2):
    if loans is None:
        loans = [loan(kind=portfolio.loan_type)]
    if payments is None:
        payments = [payment()]
    with fake_source(portfolio, version, loans, payments):
        run = sync_portfolio(portfolio, trigger=trigger, page_size=size)
    run.refresh_from_db()
    assert not StagedLoan.objects.filter(run=run).exists()
    assert not StagedPayment.objects.filter(run=run).exists()
    return run


def active(portfolio):
    return (
        WarehouseState.objects.filter(portfolio=portfolio).values().first(),
        list(Loan.objects.filter(portfolio=portfolio).order_by("id").values()),
        list(Payment.objects.filter(loan__portfolio=portfolio).order_by("id").values()),
    )


def test_check_records_outcome_without_publishing(portfolio):
    result = load(portfolio, trigger="CHECK")
    assert result.status == "CHECKED", result.errors
    assert result.finished_at
    assert active(portfolio) == (None, [], [])


def test_typed_values_and_zeroes_survive_publication(portfolio):
    result = load(portfolio)
    assert result.status == "SUCCEEDED", result.errors
    saved = Loan.objects.get(portfolio=portfolio)
    assert saved.original_loan_amount == Decimal("123456789.123456789012345678")
    assert saved.nominal_interest_rate == Decimal("0.185")
    assert saved.loan_account_number == "001"
    assert saved.loan_start_date == date(2025, 3, 15)
    assert saved.internal_rating == 0 and saved.external_rating is None
    assert saved.insurance_included is None
    assert saved.sector_code == "04"
    assert saved.payments.get().actual_payment_date is None


def test_all_six_scopes_can_use_the_same_account_number(portfolio):
    scopes = []
    for tenant_id in ("BANK001", "BANK002", "BANK003"):
        tenant, _ = Tenant.objects.get_or_create(code=tenant_id)
        for kind in ["COMMERCIAL", "RETAIL"]:
            scope, _ = Portfolio.objects.get_or_create(tenant=tenant, loan_type=kind)
            assert load(scope).status == "SUCCEEDED"
            scopes.append(scope)
    before = [active(s) for s in scopes[1:]]
    assert load(portfolio, 2, [loan("NEW")], [payment("NEW")]).status == "SUCCEEDED"
    assert [active(s) for s in scopes[1:]] == before
    assert Loan.objects.filter(insurance_included=False).count() == 3
    assert Payment.objects.count() == 6


def test_1000_then_2000_replaces_instead_of_appending(portfolio):
    for version, size in [(1, 1000), (2, 2000)]:
        keys = [f"V{version}_{i}" for i in range(size)]
        run = load(
            portfolio, version, [loan(k) for k in keys], [payment(k) for k in keys], size=500
        )
        assert run.status == "SUCCEEDED", run.errors
        assert Loan.objects.filter(portfolio=portfolio).count() == size
        assert Payment.objects.filter(loan__portfolio=portfolio).count() == size
        assert WarehouseState.objects.get(portfolio=portfolio).version == version
    assert not Loan.objects.filter(loan_account_number__startswith="V1_").exists()


@pytest.mark.parametrize(
    "loans,payments,error",
    [
        ([loan("NEW")], [payment("001")], "ORPHAN_PAYMENT"),
        ([loan(), loan()], [payment()], "DUPLICATE_LOAN"),
        ([loan()], [payment(), payment()], "DUPLICATE_INSTALLMENT"),
        ([], [], "EMPTY_LOANS"),
        ([dict(loan(), unexpected="x")], [payment()], "SCHEMA_MISMATCH"),
        (
            [dict(loan(), nominal_interest_rate="0." + "1" * 35)],
            [payment()],
            "STORAGE_VALUE_INVALID",
        ),
    ],
)
def test_rejected_candidates_preserve_current_data(portfolio, loans, payments, error):
    assert load(portfolio).status == "SUCCEEDED"
    before = active(portfolio)
    run = load(portfolio, 2, loans, payments, size=1)
    assert run.status == "FAILED"
    assert run.errors == {error: 1}
    assert active(portfolio) == before


def test_foreign_loan_cannot_satisfy_an_orphan_payment(portfolio):
    other = Portfolio.objects.create(
        tenant=Tenant.objects.create(code="BANK002"), loan_type="COMMERCIAL"
    )
    assert load(other).status == "SUCCEEDED"
    result = load(portfolio, loans=[loan("NEW")], payments=[payment("001")])
    assert result.errors == {"ORPHAN_PAYMENT": 1}
    assert result.examples[0]["row_number"] == 1
    assert active(portfolio) == (None, [], [])


def test_missing_schedule_is_a_warning(portfolio):
    result = load(portfolio, payments=[])
    assert result.status == "SUCCEEDED"
    assert result.warnings == {"LOAN_WITHOUT_PAYMENTS": 1}


def test_same_version_is_skipped_and_older_version_is_rejected(portfolio):
    assert load(portfolio, 3).status == "SUCCEEDED"
    before = active(portfolio)
    with fake_source(portfolio, 3, [loan()], [payment()]) as (bank, processor):
        result = sync_portfolio(portfolio, trigger="AUTO")
        assert result.status == "SKIPPED"
        bank.fetch_page.assert_not_called()
        processor.process_batch.assert_not_called()
    assert load(portfolio, 2).errors == {"STALE_VERSION": 1}
    assert active(portfolio) == before


def test_mid_transaction_failure_rolls_back_deleted_and_inserted_rows(portfolio):
    assert load(portfolio).status == "SUCCEEDED"
    before = active(portfolio)

    def fail_after_inserts(*args, **kwargs):
        assert Loan.objects.get(portfolio=portfolio).loan_account_number == "NEW"
        assert Payment.objects.get(loan__portfolio=portfolio).loan.loan_account_number == "NEW"
        raise DatabaseError("private detail")

    with patch.object(WarehouseState.objects, "update_or_create", side_effect=fail_after_inserts):
        result = load(portfolio, 2, [loan("NEW")], [payment("NEW")])
    assert result.errors == {"DATABASE_FAILED": 1}
    assert "private detail" not in str(result.examples)
    assert active(portfolio) == before


def test_field_errors_and_warnings_keep_counts_and_limit_examples(portfolio):
    assert load(portfolio).status == "SUCCEEDED"
    before = active(portfolio)
    with fake_source(portfolio, 2, [loan()], [payment(number=i) for i in range(1, 51)]) as (
        _,
        proc,
    ):
        original = proc.process_batch.side_effect

        def invalid(rows):
            if rows[0]["kind"] == "LOAN":
                return original(rows)
            return [
                {
                    "row_number": r["row_number"],
                    "status": "INVALID",
                    "errors": [
                        {"field": "actual_payment_date", "code": "BAD_DATE", "message": "private"}
                    ],
                    "warnings": [{"code": "DEMO_WARNING"}],
                }
                for r in rows
            ]

        proc.process_batch.side_effect = invalid
        run = sync_portfolio(portfolio, trigger="MANUAL", page_size=10)
    assert run.errors == {"BAD_DATE": 50} and run.warnings == {"DEMO_WARNING": 50}
    assert len(run.examples) == 6 and "private" not in str(run.examples)
    assert active(portfolio) == before
    assert not StagedLoan.objects.exists()


@pytest.mark.parametrize("problem", ["bank", "processor"])
def test_interrupted_page_keeps_active_rows_and_cleans_staging(portfolio, problem):
    assert load(portfolio).status == "SUCCEEDED"
    before = active(portfolio)
    with fake_source(portfolio, 2, [loan()], [payment()]) as (bank, processor):
        if problem == "bank":
            first = bank.fetch_page.side_effect(bank.latest.return_value, "LOAN", after=0, limit=1)
            bank.fetch_page.side_effect = [first, BankClientError("private")]
        else:
            first = {"row_number": 1, "status": "VALID", "data": loan()}
            processor.process_batch.side_effect = [[first], RustProcessorError("private")]
        result = sync_portfolio(portfolio, trigger="MANUAL")
    assert result.status == "FAILED"
    expected = "BANK_READ_FAILED" if problem == "bank" else "PROCESSOR_FAILED"
    assert result.errors == {expected: 1}
    assert not StagedLoan.objects.exists() and not StagedPayment.objects.exists()
    assert active(portfolio) == before


def test_lock_excludes_other_session_for_the_same_portfolio(portfolio):
    def try_second_session():
        try:
            with pytest.raises(PortfolioBusy):
                with portfolio_lock(portfolio.pk):
                    pytest.fail("The second session took the same lock")
            with portfolio_lock(portfolio.pk + 1):
                pass
        finally:
            connections.close_all()

    with portfolio_lock(portfolio.pk), ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(try_second_session).result(timeout=10)
    assert load(portfolio).status == "SUCCEEDED"


def test_next_lock_owner_recovers_abandoned_run(portfolio):
    abandoned = SyncRun.objects.create(portfolio=portfolio, trigger="MANUAL")
    StagedLoan.objects.create(run=abandoned, row_number=1, **loan())
    assert load(portfolio).status == "SUCCEEDED"
    abandoned.refresh_from_db()
    assert abandoned.errors == {"INTERRUPTED": 1}
    assert abandoned.status == "FAILED"
    assert not StagedLoan.objects.exists()


def test_operator_check_publish_and_no_change(portfolio):
    for flags, outcome in [
        ([], "CHECKED"),
        (["--publish"], "SUCCEEDED"),
        (["--publish"], "SKIPPED"),
    ]:
        out = StringIO()
        with fake_source(portfolio, 2, [loan()], [payment()]):
            call_command(
                "sync_portfolio",
                "BANK001",
                "COMMERCIAL",
                "--expect-version",
                "2",
                *flags,
                stdout=out,
            )
        assert outcome in out.getvalue()
        assert "DEMO_CUSTOMER" not in out.getvalue()
        assert WarehouseState.objects.count() == int(bool(flags))
    assert Payment.objects.count() == Loan.objects.count() == 1


def test_operator_refuses_a_different_version_before_loading(portfolio):
    out = StringIO()
    with fake_source(portfolio, 3, [loan()], [payment()]) as (bank, _):
        with pytest.raises(CommandError):
            call_command(
                "sync_portfolio",
                "BANK001",
                "COMMERCIAL",
                "--expect-version",
                "2",
                "--publish",
                stdout=out,
            )
        bank.fetch_page.assert_not_called()
    assert "SOURCE_VERSION_CHANGED" in out.getvalue()
    assert active(portfolio) == (None, [], [])
