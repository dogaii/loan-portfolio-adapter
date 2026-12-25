"""Keep one normalized page in memory and reconcile only this run's rows."""

import re
from collections import Counter
from decimal import Decimal, InvalidOperation

from django.db import connection, models
from django.db.models import Count, Exists, Max, OuterRef

from ..bank_pipeline import PipelineError, iter_processed_batches
from .models import LoanFields, PaymentFields, StagedLoan, StagedPayment

RETAIL_ONLY = {"insurance_included", "customer_district_code", "customer_province_code"}
COMMERCIAL_ONLY = {
    "loan_product_type",
    "loan_status_flag",
    "customer_region_code",
    "sector_code",
    "internal_credit_rating",
    "default_probability",
    "risk_class",
    "customer_segment",
}
OPTIONAL = {"internal_rating", "external_rating", "actual_payment_date", "loan_closing_date"}
LOAN_COLUMNS = tuple(f.name for f in LoanFields._meta.fields)
PAYMENT_COLUMNS = tuple(f.name for f in PaymentFields._meta.fields)
SOURCES = {
    ("RETAIL", "LOAN"): tuple(c for c in LOAN_COLUMNS if c not in COMMERCIAL_ONLY),
    ("COMMERCIAL", "LOAN"): tuple(c for c in LOAN_COLUMNS if c not in RETAIL_ONLY),
    ("RETAIL", "PAYMENT"): ("loan_account_number", *PAYMENT_COLUMNS),
    ("COMMERCIAL", "PAYMENT"): ("loan_account_number", *PAYMENT_COLUMNS),
}
STAGES = {"LOAN": StagedLoan, "PAYMENT": StagedPayment}
KNOWN_FIELDS = set(LOAN_COLUMNS) | set(PAYMENT_COLUMNS)
ISSUE_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,79}")


class Findings:
    """Aggregate all events. Keep at most 24 safe examples per severity."""

    def __init__(self, run):
        self.run = run
        self.samples = Counter()

    def add(self, severity, code, kind=None, number=None, field=None, count=1):
        if not isinstance(code, str) or not ISSUE_CODE.fullmatch(code):
            raise PipelineError("Invalid issue code.")
        bucket = self.run.errors if severity == "ERROR" else self.run.warnings
        # Prevent an unexpected stream of unique codes from expanding the report.
        if code not in bucket and len(bucket) >= 128:
            code = "OTHER_ISSUE"
        bucket[code] = bucket.get(code, 0) + count
        if self.samples[severity] >= 24 or self.samples[severity, code] >= 3:
            return
        self.samples[severity] += 1
        self.samples[severity, code] += 1
        self.run.examples.append(
            {
                "severity": severity,
                "code": code,
                "kind": kind,
                "row_number": number,
                "field": field if isinstance(field, str) and field in KNOWN_FIELDS else None,
            }
        )

    def record(self, row, kind):
        for key, severity in (("errors", "ERROR"), ("warnings", "WARNING")):
            items = row.get(key, [])
            if not isinstance(items, list):
                raise PipelineError("Invalid issue list.")
            for issue in items:
                code = issue.get("code") if isinstance(issue, dict) else issue
                field = issue.get("field") if isinstance(issue, dict) else None
                self.add(severity, code, kind, row["row_number"], field)


def _fits(value, field):
    """Check the storage boundary, including precision, before PostgreSQL COPY."""
    if value is None:
        return field.name in OPTIONAL
    if isinstance(field, models.DecimalField):
        if type(value) not in (str, int):
            return False
        try:
            amount = Decimal(value)
        except (InvalidOperation, ValueError):
            return False
        if not amount.is_finite() or amount < 0:
            return False
        return (
            amount.adjusted() < field.max_digits - field.decimal_places
            and amount.as_tuple().exponent >= -field.decimal_places
            and (field.name != "default_probability" or amount <= 1)
        )
    if isinstance(field, models.PositiveBigIntegerField):
        return type(value) is int and int(field.name == "installment_number") <= value < 2**63
    if isinstance(field, models.BooleanField):
        return type(value) is bool
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        return False
    if field.name == "loan_status_code":
        return value in ("ACTIVE", "CLOSED")
    if field.name == "installment_status":
        return value in ("OPEN", "PAID")
    if isinstance(field, models.DateField):
        # Rust has checked the calendar. Accept only its canonical representation.
        return bool(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value))
    return True


def _copy_page(run, batch, findings):
    model = STAGES[batch.kind]
    columns = SOURCES[batch.snapshot.loan_type, batch.kind]
    names = set(columns)
    fields = [model._meta.get_field(c) for c in columns]
    # Identifiers come only from model definitions, never from an input record.
    quote = connection.ops.quote_name
    table = quote(model._meta.db_table)
    targets = ", ".join(map(quote, ("run_id", "row_number", *columns)))
    sql = f"COPY {table} ({targets}) FROM STDIN"
    with connection.cursor() as cursor, cursor.copy(sql) as stream:
        for row in batch.rows:
            findings.record(row, batch.kind)
            if row["status"] != "VALID":
                continue
            values = row["data"]
            number = row["row_number"]
            if values.keys() != names:
                missing = sorted(names - values.keys())
                findings.add(
                    "ERROR", "SCHEMA_MISMATCH", batch.kind, number, missing[0] if missing else None
                )
                continue
            bad = next((f.name for f in fields if not _fits(values[f.name], f)), None)
            if bad:
                findings.add("ERROR", "STORAGE_VALUE_INVALID", batch.kind, number, bad)
                continue
            stream.write_row((run.pk, number, *(values[c] for c in columns)))


def stage_rows(run, bank, snapshot, processor, findings, page_size):
    counts = Counter()
    for batch in iter_processed_batches(bank, snapshot, processor, page_size=page_size):
        if batch.snapshot != snapshot or batch.kind not in STAGES:
            raise PipelineError("Unexpected input batch.")
        _copy_page(run, batch, findings)
        counts[batch.kind] += len(batch.rows)
        run.loan_count, run.payment_count = counts["LOAN"], counts["PAYMENT"]
    if (run.loan_count, run.payment_count) != (snapshot.loan_count, snapshot.payment_count):
        findings.add("ERROR", "COUNT_MISMATCH")


def _duplicates(query, fields, findings, code, kind):
    groups = (
        query.values(*fields)
        .annotate(size=Count("pk"), last_row=Max("row_number"))
        .filter(size__gt=1)
        .order_by("last_row")
    )
    for item in groups.iterator(chunk_size=500):
        findings.add("ERROR", code, kind, item["last_row"], fields[-1], item["size"] - 1)


def _unmatched(rows, other, findings, severity, code, kind):
    missing = rows.filter(
        ~Exists(other.filter(loan_account_number=OuterRef("loan_account_number")))
    )
    count = missing.count()
    if count:
        first = missing.order_by("row_number").values_list("row_number", flat=True).first()
        findings.add(severity, code, kind, first, "loan_account_number", count)


def reconcile(run, findings):
    """Use the attempt ID on both sides. Current or other tenants' loans cannot match."""
    loans = StagedLoan.objects.filter(run=run)
    payments = StagedPayment.objects.filter(run=run)
    if (
        not run.loan_count
        or loans.count() != run.loan_count
        or payments.count() != run.payment_count
    ):
        findings.add("ERROR", "STAGING_COUNT_MISMATCH")
        return
    _duplicates(loans, ["loan_account_number"], findings, "DUPLICATE_LOAN", "LOAN")
    _duplicates(
        payments,
        ["loan_account_number", "installment_number"],
        findings,
        "DUPLICATE_INSTALLMENT",
        "PAYMENT",
    )
    _unmatched(payments, loans, findings, "ERROR", "ORPHAN_PAYMENT", "PAYMENT")
    _unmatched(loans, payments, findings, "WARNING", "LOAN_WITHOUT_PAYMENTS", "LOAN")
