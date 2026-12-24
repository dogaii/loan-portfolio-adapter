import csv
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path


DATA_DIR = Path("local_data")

MISSING_VALUES = {"", "null", "none", "nan", "n/a"}

IDENTIFIER_FIELDS = {
    "loan_account_number",
    "customer_id",
}

RATE_FIELDS = {
    "nominal_interest_rate",
    "kkdf_rate",
    "bsmv_rate",
    "default_probability",
}

NUMERIC_FIELDS = {
    "days_past_due",
    "total_installment_count",
    "outstanding_installment_count",
    "paid_installment_count",
    "grace_period_months",
    "installment_number",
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


def inspect_file(path):
    print("\n" + "=" * 70)
    print("FILE:", path.name)
    print("=" * 70)

    with path.open(
        encoding="utf-8-sig",
        newline=""
    ) as file:

        reader = csv.DictReader(file, delimiter=";")
        fields = reader.fieldnames

        missing = Counter()
        invalid_numeric = Counter()

        minimums = {}
        maximums = {}

        frequencies = {
            field: Counter()
            for field in fields
            if field not in IDENTIFIER_FIELDS
            and field not in NUMERIC_FIELDS
        }

        total = 0

        for row in reader:
            total += 1

            for field in fields:
                value = (row.get(field) or "").strip()

                if value.lower() in MISSING_VALUES:
                    missing[field] += 1
                    continue

                if field in IDENTIFIER_FIELDS:
                    continue

                if field in NUMERIC_FIELDS:
                    try:
                        number = Decimal(value)

                        if not number.is_finite():
                            raise InvalidOperation

                        minimums[field] = min(
                            minimums.get(field, number),
                            number
                        )

                        maximums[field] = max(
                            maximums.get(field, number),
                            number
                        )

                    except InvalidOperation:
                        invalid_numeric[field] += 1

                else:
                    frequencies[field][value] += 1

        print("Total records:", total)

        for field in fields:
            print("\nFIELD:", field)

            ratio = (
                missing[field] / total * 100
                if total else 0
            )

            print(
                f"  Missing: {missing[field]} "
                f"({ratio:.2f}%)"
            )

            if field in NUMERIC_FIELDS:
                print("  Min:", minimums.get(field))
                print("  Max:", maximums.get(field))
                print(
                    "  Invalid numeric:",
                    invalid_numeric[field]
                )

            elif field in frequencies:
                counter = frequencies[field]

                print("  Unique values:", len(counter))

                limit = (
                    10 if field in RATE_FIELDS
                    or field.endswith("_date")
                    else 20
                )

                print(
                    "  Most frequent:",
                    counter.most_common(limit)
                )


if __name__ == "__main__":
    for path in sorted(DATA_DIR.glob("*.csv")):
        inspect_file(path)