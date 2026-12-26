"""Deterministic, synthetic RETAIL pairs. No bank, database or original CSV needed."""

import csv
import hashlib
import json
import tempfile
from functools import lru_cache
from pathlib import Path

LIMIT = 200_000_000
TERM = 12
PAID = 3
LOANS = "retail_credit.csv"
PAYMENTS = "retail_payment_plan.csv"
HEADERS = {
    LOANS: (
        "customer_id;customer_type;loan_account_number;loan_status_code;days_past_due;"
        "final_maturity_date;total_installment_count;outstanding_installment_count;"
        "paid_installment_count;first_payment_date;original_loan_amount;"
        "outstanding_principal_balance;nominal_interest_rate;total_interest_amount;"
        "kkdf_rate;kkdf_amount;bsmv_rate;bsmv_amount;grace_period_months;"
        "installment_frequency;loan_start_date;loan_closing_date;insurance_included;"
        "customer_district_code;customer_province_code;internal_rating;external_rating"
    ),
    PAYMENTS: (
        "loan_account_number;installment_number;actual_payment_date;scheduled_payment_date;"
        "installment_amount;principal_component;interest_component;kkdf_component;"
        "bsmv_component;installment_status;remaining_principal;remaining_interest;"
        "remaining_kkdf;remaining_bsmv"
    ),
}
HEADER_BYTES = {key: (value + "\r\n").encode("ascii") for key, value in HEADERS.items()}


class BenchmarkError(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise BenchmarkError(message)


@lru_cache(maxsize=100)
def _patterns(offset):
    """Fixed-width synthetic fields. Reuse 100 principal amounts, never loan IDs."""
    principal = 1000 + offset
    balance = (TERM - PAID) * principal
    loan = (
        f"CUST_######;I;LOAN_######;A;0;20251215;12;9;3;20250115;"
        f"{TERM * principal}.00;{balance}.00;0;0.00;0;0.00;0;0.00;0;1;20241215;;"
        f"H;DISTRICT_B;PROVINCE_1;{offset % 9 + 1};1300\r\n"
    )
    rows = []
    for number in range(1, TERM + 1):
        date = f"2025-{number:02d}-15"
        actual = date.replace("-", "") if number <= PAID else ""
        status = "K" if actual else "A"
        remaining = (TERM - number) * principal
        rows.append(
            f"LOAN_######;{number};{actual};{date};{principal}.00;{principal}.00;"
            f"0.00;0.00;0.00;{status};{remaining}.00;0.00;0.00;0.0\r\n"
        )
    return loan.encode("ascii"), "".join(rows).encode("ascii")


def layout(target):
    """Count whole loan groups, then budget one extra decimal digit per selected row."""
    require(type(target) is int and 200_000 <= target <= LIMIT + 1, "Unsupported CSV size.")
    width = len(_patterns(0)[1])
    groups, extra = divmod(target - len(HEADER_BYTES[PAYMENTS]), width)
    require(0 < groups < 1_000_000 and extra <= TERM * groups, "Cannot fit whole groups.")
    return groups, extra


def write_pair(folder, target):
    """Write only to a new directory. All amounts are exact ASCII decimal strings."""
    groups, extra = layout(target)
    folder.mkdir(mode=0o700)
    with (folder / LOANS).open("xb") as loans, (folder / PAYMENTS).open("xb") as payments:
        loans.write(HEADER_BYTES[LOANS])
        payments.write(HEADER_BYTES[PAYMENTS])
        for index in range(1, groups + 1):
            serial = f"{index:06d}".encode("ascii")
            loan, schedule = _patterns((index - 1) % 100)
            if extra:
                # 0.0 and 0.00 mean the same amount. Never truncate a row or add junk.
                n = min(TERM, extra)
                schedule = schedule.replace(b";0.0\r\n", b";0.00\r\n", n)
                extra -= n
            loans.write(loan.replace(b"######", serial))
            payments.write(schedule.replace(b"######", serial))
    require(extra == 0 and (folder / PAYMENTS).stat().st_size == target, "Byte count mismatch.")


def file_info(path):
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"bytes": path.stat().st_size, "sha256": digest}


def describe(folder, target):
    groups, _ = layout(target)
    return {
        "format": 1,
        "loan_type": "RETAIL",
        "bare_rate_unit": "PERCENT_POINTS",
        "loans": groups,
        "payments": groups * TERM,
        "files": {name: file_info(folder / name) for name in HEADERS},
    }


def ensure_pair(folder, target):
    """Publish complete files together. Verify previous runs instead of replacing them."""
    require(folder.resolve() == folder.absolute(), "Refusing a linked benchmark folder.")
    if folder.exists():
        for name in (*HEADERS, "manifest.json"):
            path = folder / name
            require(path.is_file() and not path.is_symlink(), "Incomplete benchmark folder.")
        manifest = folder / "manifest.json"
        require(manifest.stat().st_size < 8192, "Unexpected manifest.")
        saved = json.loads(manifest.read_text(encoding="utf-8"))
        require(
            saved == describe(folder, target) and saved["files"][PAYMENTS]["bytes"] == target,
            "Existing benchmark files differ. They were left unchanged.",
        )
        return saved, False
    with tempfile.TemporaryDirectory(dir=folder.parent, prefix=".building-") as tmp:
        candidate = Path(tmp) / "pair"
        write_pair(candidate, target)
        meta = describe(candidate, target)
        (candidate / "manifest.json").write_text(
            json.dumps(meta, indent=2) + "\n", encoding="utf-8"
        )
        require(not folder.exists(), "Another generation finished first.")
        candidate.rename(folder)
    return meta, True


def checked_rows(folder, filename, target):
    """Validate ordered synthetic keys in constant space. Not a validator for arbitrary CSVs."""
    groups, _ = layout(target)
    loan = filename == LOANS
    expected = groups if loan else groups * TERM
    if not loan:
        require((folder / filename).stat().st_size == target, "Unexpected payment file length.")
    with (folder / filename).open("r", encoding="ascii", newline="") as stream:
        reader = csv.reader(stream, delimiter=";", strict=True)
        header = HEADERS[filename].split(";")
        require(next(reader, None) == header, "CSV header mismatch.")
        account = header.index("loan_account_number")
        seen = 0
        for seen, row in enumerate(reader, 1):
            require(len(row) == len(header), f"{filename} row {seen} has a wrong column count.")
            index = seen if loan else (seen - 1) // TERM + 1
            require(row[account] == f"LOAN_{index:06d}", f"{filename} row {seen} loan ID mismatch.")
            if loan:
                require(row[6:9] == ["12", "9", "3"], f"Incorrect term at loan {seen}.")
            else:
                require(
                    row[1] == str((seen - 1) % TERM + 1),
                    f"Installment sequence mismatch at {seen}.",
                )
            yield dict(zip(header, row, strict=True))
        require(seen == expected, f"{filename} expected {expected} rows, found {seen}.")
