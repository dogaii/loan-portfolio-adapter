import pytest

from django.core.management import call_command
from django.db import IntegrityError, transaction, connection
from django.db.models.deletion import ProtectedError

from adapter.models import Tenant, Portfolio, LoanType


pytestmark = pytest.mark.django_db


@pytest.fixture
def tenant():
    return Tenant.objects.create(code="BANK001")


def test_seed_tenants_is_idempotent():
    call_command("seed_tenants")
    call_command("seed_tenants")

    assert Tenant.objects.count() == 3
    assert Portfolio.objects.count() == 6


def test_duplicate_portfolio_rejected(tenant):
    Portfolio.objects.create(
        tenant=tenant,
        loan_type=LoanType.RETAIL
    )

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Portfolio.objects.create(
                tenant=tenant,
                loan_type=LoanType.RETAIL
            )


def test_invalid_loan_type_rejected(tenant):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Portfolio.objects.create(
                tenant=tenant,
                loan_type="UNKNOWN"
            )


def test_portfolio_requires_existing_tenant():
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Portfolio.objects.create(
                tenant_id="BANK999",
                loan_type=LoanType.RETAIL
            )

            with connection.cursor() as cursor:
                cursor.execute(
                    "SET CONSTRAINTS ALL IMMEDIATE"
                )


def test_tenant_with_portfolio_cannot_be_deleted(tenant):
    Portfolio.objects.create(
        tenant=tenant,
        loan_type=LoanType.RETAIL
    )

    with pytest.raises(ProtectedError):
        tenant.delete()