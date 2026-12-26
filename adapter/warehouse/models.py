"""Typed warehouse rows and run-local candidates for the adapter application."""

from django.db import models


class SyncRun(models.Model):
    class Status(models.TextChoices):
        RUNNING = "RUNNING"
        CHECKED = "CHECKED"
        SUCCEEDED = "SUCCEEDED"
        FAILED = "FAILED"
        SKIPPED = "SKIPPED"

    class Trigger(models.TextChoices):
        CHECK = "CHECK"
        MANUAL = "MANUAL"
        AUTO = "AUTO"

    portfolio = models.ForeignKey(
        "adapter.Portfolio", on_delete=models.PROTECT, related_name="sync_runs"
    )
    source_version = models.PositiveBigIntegerField(null=True)
    trigger = models.CharField(max_length=8, choices=Trigger.choices)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.RUNNING)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True)
    loan_count = models.PositiveBigIntegerField(default=0)
    payment_count = models.PositiveBigIntegerField(default=0)
    errors = models.JSONField(default=dict)
    warnings = models.JSONField(default=dict)
    examples = models.JSONField(default=list)

    class Meta:
        indexes = [models.Index(fields=("portfolio", "-started_at"), name="run_by_portfolio")]
        constraints = [
            models.UniqueConstraint(
                fields=("portfolio",),
                condition=models.Q(status="RUNNING"),
                name="one_running_import_per_portfolio",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(status="RUNNING", finished_at__isnull=True)
                    | models.Q(
                        status__in=["CHECKED", "SUCCEEDED", "FAILED", "SKIPPED"],
                        finished_at__isnull=False,
                    )
                ),
                name="valid_import_completion",
            ),
        ]


class WarehouseState(models.Model):
    """One row per portfolio after its first successful publication."""

    portfolio = models.OneToOneField(
        "adapter.Portfolio",
        primary_key=True,
        on_delete=models.PROTECT,
        related_name="warehouse_state",
    )
    version = models.PositiveBigIntegerField()
    source_published_at = models.DateTimeField()
    synced_at = models.DateTimeField()
    bare_rate_unit = models.CharField(max_length=16)
    loan_count = models.PositiveBigIntegerField()
    payment_count = models.PositiveBigIntegerField()

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(version__gte=1, loan_count__gte=1),
                name="warehouse_nonempty_version",
            )
        ]


def decimal_field(**options):
    # Keep extra scale for percent and basis-point conversions.
    return models.DecimalField(max_digits=70, decimal_places=34, **options)


class LoanFields(models.Model):
    """24 common fields and the type-specific columns for both loan files."""

    loan_account_number = models.TextField()
    customer_id = models.TextField()
    customer_type = models.TextField()
    loan_status_code = models.TextField()
    days_past_due = models.PositiveBigIntegerField()
    final_maturity_date = models.DateField()
    total_installment_count = models.PositiveBigIntegerField()
    outstanding_installment_count = models.PositiveBigIntegerField()
    paid_installment_count = models.PositiveBigIntegerField()
    first_payment_date = models.DateField()
    original_loan_amount = decimal_field()
    outstanding_principal_balance = decimal_field()
    nominal_interest_rate = decimal_field()
    total_interest_amount = decimal_field()
    kkdf_rate = decimal_field()
    kkdf_amount = decimal_field()
    bsmv_rate = decimal_field()
    bsmv_amount = decimal_field()
    grace_period_months = models.PositiveBigIntegerField()
    installment_frequency = models.TextField()
    loan_start_date = models.DateField()
    loan_closing_date = models.DateField(null=True)
    internal_rating = models.PositiveBigIntegerField(null=True)
    external_rating = models.PositiveBigIntegerField(null=True)

    # RETAIL
    insurance_included = models.BooleanField(null=True)
    customer_district_code = models.TextField(null=True)
    customer_province_code = models.TextField(null=True)

    # COMMERCIAL
    loan_product_type = models.TextField(null=True)
    loan_status_flag = models.TextField(null=True)
    customer_region_code = models.TextField(null=True)
    sector_code = models.TextField(null=True)
    internal_credit_rating = models.PositiveBigIntegerField(null=True)
    default_probability = decimal_field(null=True)
    risk_class = models.TextField(null=True)
    customer_segment = models.TextField(null=True)

    class Meta:
        abstract = True


class PaymentFields(models.Model):
    # The account number comes from the loan FK in the current table.
    installment_number = models.PositiveBigIntegerField()
    actual_payment_date = models.DateField(null=True)
    scheduled_payment_date = models.DateField()
    installment_amount = decimal_field()
    principal_component = decimal_field()
    interest_component = decimal_field()
    kkdf_component = decimal_field()
    bsmv_component = decimal_field()
    installment_status = models.TextField()
    remaining_principal = decimal_field()
    remaining_interest = decimal_field()
    remaining_kkdf = decimal_field()
    remaining_bsmv = decimal_field()

    class Meta:
        abstract = True


class StagedLoan(LoanFields):
    run = models.ForeignKey(SyncRun, on_delete=models.CASCADE)
    row_number = models.PositiveBigIntegerField()

    class Meta:
        indexes = [models.Index(fields=("run", "loan_account_number"), name="stage_loan_key")]
        constraints = [
            models.UniqueConstraint(fields=("run", "row_number"), name="stage_loan_row")
        ]


class StagedPayment(PaymentFields):
    run = models.ForeignKey(SyncRun, on_delete=models.CASCADE)
    row_number = models.PositiveBigIntegerField()
    loan_account_number = models.TextField()

    class Meta:
        indexes = [
            models.Index(
                fields=("run", "loan_account_number", "installment_number"),
                name="stage_payment_key",
            )
        ]
        constraints = [
            models.UniqueConstraint(fields=("run", "row_number"), name="stage_payment_row")
        ]


class Loan(LoanFields):
    portfolio = models.ForeignKey(
        "adapter.Portfolio", on_delete=models.PROTECT, related_name="loans"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("portfolio", "loan_account_number"), name="warehouse_loan_key"
            ),
            models.CheckConstraint(
                condition=models.Q(loan_status_code__in=["ACTIVE", "CLOSED"]),
                name="warehouse_loan_status",
            ),
        ]


class Payment(PaymentFields):
    # A single FK is the entire scope. There is no independent tenant to spoof.
    loan = models.ForeignKey(Loan, on_delete=models.CASCADE, related_name="payments")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("loan", "installment_number"), name="warehouse_installment_key"
            ),
            models.CheckConstraint(
                condition=models.Q(installment_number__gte=1),
                name="warehouse_installment_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(installment_status__in=["OPEN", "PAID"]),
                name="warehouse_installment_status",
            ),
        ]


class StatusReview(models.Model):
    """One status decision per input row. Scope is inherited exclusively from its run."""

    run = models.ForeignKey(SyncRun, on_delete=models.CASCADE, related_name="status_reviews")
    row_number = models.PositiveBigIntegerField()
    field = models.CharField(max_length=24)
    source = models.CharField(max_length=40, null=True)
    code = models.CharField(max_length=8)
    outcome = models.CharField(max_length=20)
    origin = models.CharField(max_length=12)
    policy = models.CharField(max_length=80)
    created_at = models.DateTimeField(auto_now_add=True)
    # Only a fresh, Rust-verified proposal gets a key. Publication is checked on read.
    cache_key = models.CharField(max_length=40, null=True)

    class Meta:
        indexes = [
            models.Index(fields=("run", "-id"), name="review_by_run"),
            models.Index(
                fields=("policy", "-created_at"),
                condition=models.Q(cache_key__isnull=False),
                name="review_fresh_candidates",
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=("run", "field", "row_number"), name="one_review_per_status"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(field="loan_status_code", code__in=["ACTIVE", "CLOSED", "UNKNOWN"])
                    | models.Q(field="installment_status", code__in=["OPEN", "PAID", "UNKNOWN"])
                ),
                name="review_field_code",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(outcome="mapped", source__isnull=False) & ~models.Q(code="UNKNOWN")
                    | ~models.Q(outcome="mapped") & models.Q(code="UNKNOWN")
                ),
                name="review_result_consistent",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(cache_key__isnull=True)
                    | models.Q(origin="model", outcome="mapped")
                ),
                name="review_cache_source",
            ),
        ]
