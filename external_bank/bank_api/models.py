from django.db import models


class BankTenant(models.Model):
    code = models.CharField(
        max_length=7,
        primary_key=True
    )

    def __str__(self):
        return self.code


class LoanType(models.TextChoices):
    RETAIL = "RETAIL", "Retail"
    COMMERCIAL = "COMMERCIAL", "Commercial"


class BankPortfolio(models.Model):
    tenant = models.ForeignKey(
        BankTenant,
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
                name="unique_bank_portfolio"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    loan_type__in=LoanType.values
                ),
                name="valid_bank_loan_type"
            )
        ]

    def __str__(self):
        return f"{self.tenant_id} - {self.loan_type}"

class BareRateUnit(models.TextChoices):
    PERCENT_POINTS = "PERCENT_POINTS", "Percentage points"
    FRACTION = "FRACTION", "Decimal fraction"


class SourceSnapshot(models.Model):
    portfolio = models.ForeignKey(
        BankPortfolio,
        on_delete=models.PROTECT,
        related_name="snapshots"
    )

    version = models.PositiveBigIntegerField(
        null=True,
        blank=True
    )

    loan_count = models.PositiveBigIntegerField(default=0)
    payment_count = models.PositiveBigIntegerField(default=0)

    bare_rate_unit = models.CharField(
        max_length=16,
        choices=BareRateUnit.choices,
        default=BareRateUnit.PERCENT_POINTS
    )

    created_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["portfolio", "version"],
                name="unique_bank_snapshot_version"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        version__isnull=True,
                        published_at__isnull=True
                    )
                    | models.Q(
                        version__isnull=False,
                        version__gte=1,
                        published_at__isnull=False
                    )
                ),
                name="valid_snapshot_publication"
            )
        ]

class RecordKind(models.TextChoices):
    LOAN = "LOAN", "Loan"
    PAYMENT = "PAYMENT", "Payment"


class RawRecord(models.Model):
    snapshot = models.ForeignKey(
        SourceSnapshot,
        on_delete=models.CASCADE,
        related_name="records"
    )

    kind = models.CharField(
        max_length=7,
        choices=RecordKind.choices
    )

    row_number = models.PositiveBigIntegerField()

    data = models.JSONField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["snapshot", "kind", "row_number"],
                name="unique_snapshot_record"
            ),
            models.CheckConstraint(
                condition=models.Q(row_number__gte=1),
                name="valid_raw_row_number"
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=RecordKind.values),
                name="valid_raw_record_kind"
            )
        ]

class BankAPIKey(models.Model):
    tenant = models.ForeignKey(
        BankTenant,
        on_delete=models.CASCADE,
        related_name="api_keys"
    )

    key_digest = models.CharField(
        max_length=64,
        unique=True
    )

    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Bank API key for {self.tenant_id}"