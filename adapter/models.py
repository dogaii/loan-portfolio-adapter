from django.db import models


class Tenant(models.Model):
    code = models.CharField(
        max_length=7,
        primary_key=True
    )

    def __str__(self):
        return self.code


class LoanType(models.TextChoices):
    RETAIL = "RETAIL", "Retail"
    COMMERCIAL = "COMMERCIAL", "Commercial"


class Portfolio(models.Model):
    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.PROTECT,
        related_name="portfolios"
    )

    loan_type = models.CharField(
        max_length=10,
        choices=LoanType.choices
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "loan_type"],
                name="unique_tenant_portfolio"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    loan_type__in=LoanType.values
                ),
                name="valid_portfolio_loan_type"
            )
        ]

    def __str__(self):
        return f"{self.tenant_id} - {self.loan_type}"
class TenantAPIKey(models.Model):
    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.CASCADE,
        related_name="api_keys"
    )

    key_digest = models.CharField(
        max_length=64,
        unique=True
    )

    is_active = models.BooleanField(
        default=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    def __str__(self):
        return f"API key for {self.tenant_id}"


# Register the warehouse models with the existing adapter app.
from .warehouse.models import (  # noqa: E402, F401
    Loan,
    Payment,
    StagedLoan,
    StagedPayment,
    SyncRun,
    WarehouseState,
)
