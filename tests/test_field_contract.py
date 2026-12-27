"""Black-box field checks against the release Rust processor. No DB, bank, AI or private CSV."""

import re
from contextlib import closing
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple

import pytest
from adapter.normalizers.rust_processor import RustProcessor
from scripts.large_csv import LOANS, PAYMENTS, checked_rows, write_pair

SCHEMAS = {
    ("RETAIL", "LOAN"): 27,
    ("COMMERCIAL", "LOAN"): 32,
    ("RETAIL", "PAYMENT"): 14,
    ("COMMERCIAL", "PAYMENT"): 14,
}
OPTIONAL = {"internal_rating", "external_rating", "loan_closing_date", "actual_payment_date"}
COUNTS = {
    "days_past_due",
    "total_installment_count",
    "paid_installment_count",
    "outstanding_installment_count",
    "grace_period_months",
    "installment_number",
    "internal_rating",
    "external_rating",
    "internal_credit_rating",
}
MONEY = {
    "original_loan_amount",
    "outstanding_principal_balance",
    "total_interest_amount",
    "kkdf_amount",
    "bsmv_amount",
    "installment_amount",
    "principal_component",
    "interest_component",
    "kkdf_component",
    "bsmv_component",
    "remaining_principal",
    "remaining_interest",
    "remaining_kkdf",
    "remaining_bsmv",
}
RATES = {"nominal_interest_rate", "kkdf_rate", "bsmv_rate"}
REJECT = object()


class Case(NamedTuple):
    name: str
    field: str
    value: str
    expected: object = REJECT
    unit: str = "PERCENT_POINTS"


@lru_cache(maxsize=1)
def _retail_samples():
    with TemporaryDirectory(prefix="teamsec-fields-") as folder:
        root = Path(folder) / "synthetic"
        write_pair(root, 200_000)
        samples = {}
        for kind, name in (("LOAN", LOANS), ("PAYMENT", PAYMENTS)):
            with closing(checked_rows(root, name, 200_000)) as rows:
                samples[kind] = next(rows)
        return samples


def sample(loan_type, kind):
    data = _retail_samples()[kind].copy()
    if kind == "LOAN" and loan_type == "COMMERCIAL":
        for name in ("insurance_included", "customer_district_code", "customer_province_code"):
            del data[name]
        data.update(
            customer_type="T",
            loan_product_type="4",
            loan_status_flag="A",
            customer_region_code="REGION_1",
            sector_code="4",
            internal_credit_rating="3",
            default_probability="0.0217",
            risk_class="1",
            customer_segment="1",
        )
    assert len(data) == SCHEMAS[loan_type, kind]
    return data


def blanks(data):
    for field in data:
        if field in OPTIONAL:
            yield Case("nullable", field, "  ", None)
        else:
            yield Case("required", field, "  ")


def invalid(data):
    for field in data:
        if field.endswith("_date"):
            yield Case("invalid calendar date", field, "20250229")
        elif field in COUNTS:
            yield Case("negative integer", field, "-1")
            yield Case("fractional count", field, "1.5")
            if field == "installment_number":
                yield Case("zero installment number", field, "0")
        elif field in MONEY | RATES | {"default_probability"}:
            yield Case("negative decimal", field, "-1")
            yield Case("invalid decimal", field, "two")
            yield Case("nonfinite", field, "NaN")
            yield Case("nonfinite", field, "Infinity")
            if field == "default_probability":
                yield Case("above one", field, "1.0001")
        elif field in ("loan_status_code", "installment_status", "insurance_included"):
            yield Case("unknown category", field, "ZZZX")


def valid(data):
    yield Case("trim and preserve zeros", "loan_account_number", "  00042  ", "00042")
    for field in data:
        if field in COUNTS:
            minimum = int(field == "installment_number")
            yield Case("integer boundary", field, str(minimum), minimum)
        elif field in MONEY:
            yield Case("zero amount", field, "0.00", Decimal(0))
            yield Case("exact amount", field, "101.25", Decimal("101.25"))
        elif field in RATES:
            for text, unit in (
                ("18.5%", "PERCENT_POINTS"),
                ("1850 bps", "PERCENT_POINTS"),
                ("0.185", "FRACTION"),
                ("18.5", "PERCENT_POINTS"),
            ):
                yield Case("rate " + unit, field, text, Decimal("0.185"), unit)
            yield Case("bare percent points", field, "0.185", Decimal("0.00185"))
        elif field == "default_probability":
            for text in ("0", "0.0217", "1"):
                yield Case("probability", field, text, Decimal(text))
        elif field.endswith("_date"):
            for text in ("20240115", "15.01.2024", "2024-01-15"):
                yield Case("date format", field, text, "2024-01-15")
            yield Case("leap day", field, "29.02.2024", "2024-02-29")
        elif field in ("loan_status_code", "installment_status"):
            for text in ("K", "Kapalı", "Paid"):
                code = "CLOSED" if field == "loan_status_code" else "PAID"
                yield Case("status alias", field, text, code)
        elif field == "insurance_included":
            yield Case("true", field, "E", True)
            yield Case("false", field, "H", False)


GROUPS = {"blank": blanks, "invalid": invalid, "valid": valid}


def _matches(value, expected):
    if isinstance(expected, Decimal):
        if type(value) not in (str, int):
            return False
        try:
            parsed = Decimal(value)
        except InvalidOperation:
            return False
        return parsed.is_finite() and parsed == expected
    return type(value) is type(expected) and value == expected


def _problem(case, result):
    errors = result.get("errors", [])
    if case.expected is REJECT:
        if result.get("status") != "INVALID":
            return "accepted invalid input"
        if not isinstance(errors, list) or not any(
            isinstance(e, dict)
            and e.get("field") == case.field
            and isinstance(e.get("code"), str)
            and e["code"]
            for e in errors
        ):
            return "missing field-specific error"
        return None
    if result.get("status") != "VALID" or errors:
        codes = (
            [
                e["code"]
                for e in errors
                if isinstance(e, dict)
                and isinstance(e.get("code"), str)
                and re.fullmatch(r"[A-Z_0-9]{1,70}", e["code"])
            ]
            if isinstance(errors, list)
            else []
        )
        return "rejected valid input " + ", ".join(codes[:3])
    data = result.get("data")
    if not isinstance(data, dict) or case.field not in data:
        return "missing output field"
    if not _matches(data[case.field], case.expected):
        return "unexpected normalized value or type"
    return None


def evaluate(processor, loan_type, kind, cases):
    base = sample(loan_type, kind)
    inputs = [
        {
            "kind": kind,
            "loan_type": loan_type,
            "row_number": i,
            "bare_rate_unit": case.unit,
            "data": {**base, case.field: case.value},
        }
        for i, case in enumerate(cases, 1)
    ]
    results = list(processor.process_batch(inputs))
    if len(results) != len(cases):
        return [f"response count {len(results)} instead of {len(cases)}"]
    failures = []
    for i, (case, result) in enumerate(zip(cases, results, strict=True), 1):
        if (
            not isinstance(result, dict)
            or type(result.get("row_number")) is not int
            or result.get("row_number") != i
        ):
            failures.append(f"response order at {i}")
            continue
        error = _problem(case, result)
        if error:
            failures.append(f"{case.field} | {case.name} {case.value!r} | {error}")
    return failures


@pytest.mark.parametrize("loan_type,kind", list(SCHEMAS))
@pytest.mark.parametrize("group", list(GROUPS))
def test_field_contract(loan_type, kind, group):
    data = sample(loan_type, kind)
    cases = list(GROUPS[group](data))
    assert cases
    failures = evaluate(RustProcessor(), loan_type, kind, cases)
    assert not failures, "\n".join(failures)
