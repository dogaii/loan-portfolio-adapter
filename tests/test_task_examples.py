"""Exercise the task sheet examples through the actual release Rust executable."""

from decimal import Decimal
from unittest.mock import patch

import pytest
from adapter.bank_client import BankPage, BankSnapshot
from adapter.models import Loan, Payment, Portfolio, Tenant, WarehouseState
from adapter.normalizers.rust_processor import RustProcessor
from adapter.warehouse.service import sync_portfolio
from django.utils import timezone


def loan(number, rate, unit, date, status):
    return {
        "row_number": number,
        "kind": "LOAN",
        "loan_type": "COMMERCIAL",
        "bare_rate_unit": unit,
        "data": {
            "loan_account_number": f"TEST_{number:03d}",
            "customer_id": "CUST_98765",
            "customer_type": "T",
            "loan_product_type": "4",
            "loan_status_code": status,
            "loan_status_flag": "A",
            "days_past_due": "0",
            "final_maturity_date": "20250101",
            "total_installment_count": "1",
            "outstanding_installment_count": "0",
            "paid_installment_count": "1",
            "first_payment_date": "20250101",
            "original_loan_amount": "1000",
            "outstanding_principal_balance": "0",
            "nominal_interest_rate": rate,
            "total_interest_amount": "185",
            "kkdf_rate": "0",
            "kkdf_amount": "0",
            "bsmv_rate": "0",
            "bsmv_amount": "0",
            "grace_period_months": "0",
            "installment_frequency": "1",
            "loan_start_date": date,
            "loan_closing_date": "20250101",
            "customer_region_code": "REGION_1",
            "sector_code": "4",
            "internal_credit_rating": "3",
            "default_probability": "0.0217",
            "risk_class": "1",
            "customer_segment": "1",
            "internal_rating": "8",
            "external_rating": "800",
        },
    }


def test_sheet_examples_produce_one_date_rate_and_loan_status():
    rows = [
        loan(1, "18.5%", "FRACTION", "20240115", "K"),
        loan(2, "0.185", "FRACTION", "15.01.2024", "Kapalı"),
        loan(3, "1850 bps", "FRACTION", "2024-01-15", "Paid"),
    ]
    results = list(RustProcessor().process_batch(rows))
    assert len(results) == 3
    for row in results:
        assert row["status"] == "VALID", row.get("errors")
        assert row["data"]["loan_start_date"] == "2024-01-15"
        assert Decimal(row["data"]["nominal_interest_rate"]) == Decimal("0.185")
        assert row["data"]["loan_status_code"] == "CLOSED"
        assert Decimal(row["data"]["default_probability"]) == Decimal("0.0217")


def test_bare_rate_unit_is_explicit_for_the_masked_feed():
    rows = [
        loan(1, "18.5", "PERCENT_POINTS", "20240115", "K"),
        loan(2, "0.185", "PERCENT_POINTS", "20240115", "K"),
    ]
    results = list(RustProcessor().process_batch(rows))
    assert len(results) == 2
    for row in results:
        assert row["status"] == "VALID", row.get("errors")
    rates = [Decimal(r["data"]["nominal_interest_rate"]) for r in results]
    assert rates == [Decimal("0.185"), Decimal("0.00185")]


def payment(account):
    return {
        "loan_account_number": account,
        "installment_number": "1",
        "actual_payment_date": "20250101",
        "scheduled_payment_date": "20250101",
        "installment_amount": "1185",
        "principal_component": "1000",
        "interest_component": "185",
        "kkdf_component": "0",
        "bsmv_component": "0",
        "installment_status": "Paid",
        "remaining_principal": "0",
        "remaining_interest": "0",
        "remaining_kkdf": "0",
        "remaining_bsmv": "0",
    }


def publish_test_rows(scope, version, loan_id, payment_id):
    """Replace only the HTTP client. Use Rust, staging and the test database."""
    data = loan(1, "18.5%", "PERCENT_POINTS", "20240115", "K")["data"]
    data["loan_account_number"] = loan_id
    if scope.loan_type == "RETAIL":
        for key in (
            "loan_product_type",
            "loan_status_flag",
            "customer_region_code",
            "sector_code",
            "internal_credit_rating",
            "default_probability",
            "risk_class",
            "customer_segment",
        ):
            del data[key]
        data.update(
            customer_type="I",
            insurance_included="E",
            customer_district_code="DISTRICT_B",
            customer_province_code="PROVINCE_1",
        )
    snapshot = BankSnapshot(
        scope.tenant_id, scope.loan_type, version, 1, 1, "PERCENT_POINTS", timezone.now()
    )

    def fetch(info, kind, *, after, limit):
        assert info == snapshot and after == 0 and limit > 0
        value = data if kind == "LOAN" else payment(payment_id)
        return BankPage(
            scope.tenant_id,
            scope.loan_type,
            version,
            kind,
            1,
            None,
            [{"row_number": 1, "data": value}],
        )

    with patch("adapter.warehouse.service.BankClient") as factory:
        client = factory.return_value.__enter__.return_value
        client.latest.return_value = snapshot
        client.fetch_page.side_effect = fetch
        return sync_portfolio(scope, trigger="MANUAL", expected_version=version)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", ["COMMERCIAL", "RETAIL"])
def test_real_rust_and_database_reject_payment_for_previous_loan(kind):
    tenant = Tenant.objects.create(code="BANK001")
    scope = Portfolio.objects.create(tenant=tenant, loan_type=kind)
    first = publish_test_rows(scope, 1, "TEST_001", "TEST_001")
    assert first.status == "SUCCEEDED", first.errors
    stored = Loan.objects.get(portfolio=scope)
    installment = Payment.objects.get(loan=stored)
    assert installment.installment_status == "PAID"
    assert stored.nominal_interest_rate == Decimal("0.185")
    if kind == "RETAIL":
        assert stored.insurance_included is True
    before = WarehouseState.objects.filter(portfolio=scope).values().get()
    bad = publish_test_rows(scope, 2, "TEST_002", "TEST_001")
    assert bad.status == "FAILED"
    assert bad.errors == {"ORPHAN_PAYMENT": 1}
    assert WarehouseState.objects.filter(portfolio=scope).values().get() == before
    assert Loan.objects.get(portfolio=scope).pk == stored.pk
    assert Payment.objects.get(loan__portfolio=scope).pk == installment.pk
