import time

from collections import Counter
from itertools import batched
from pathlib import Path

from adapter.normalizers.rust_processor import RustProcessor
from external_bank.bank_api.csv_reader import iter_csv_records

DATA_DIR = Path(__file__).resolve().parents[1] / "local_data"

FILES = [
    ("commercial_credit_masked.csv", "COMMERCIAL", "LOAN"),
    ("commercial_payment_plan_masked.csv", "COMMERCIAL", "PAYMENT"),
    ("retail_credit_masked.csv", "RETAIL", "LOAN"),
    ("retail_payment_plan_masked.csv", "RETAIL", "PAYMENT"),
]


def process_file(processor, filename, loan_type, kind):
    valid = 0
    invalid = 0

    errors = Counter()
    warnings = Counter()

    start = time.perf_counter()

    with (DATA_DIR / filename).open("rb") as file:
        records = iter_csv_records(file, loan_type, kind)

        for batch in batched(records, 1000):
            inputs = [
                {
                    "loan_type": loan_type,
                    "kind": kind,
                    "row_number": row_number,
                    "bare_rate_unit": "PERCENT_POINTS",
                    "data": data,
                }
                for row_number, data in batch
            ]

            outputs = processor.process_batch(inputs)

            for output in outputs:
                if output["status"] == "VALID":
                    valid += 1
                else:
                    invalid += 1

                    for error in output["errors"]:
                        errors[
                            (error["field"], error["code"])
                        ] += 1

                for warning in output["warnings"]:
                    warnings[warning["code"]] += 1

    elapsed = time.perf_counter() - start

    print("\n" + "=" * 60)
    print("File:", filename)
    print("Total records:", valid + invalid)
    print("Valid:", valid)
    print("Invalid:", invalid)
    print("Errors:", dict(errors))
    print("Warnings:", dict(warnings))
    print(f"Processing time: {elapsed:.2f} seconds")

    return valid + invalid


def main():
    processor = RustProcessor()

    start = time.perf_counter()
    total = 0

    for filename, loan_type, kind in FILES:
        total += process_file(
            processor,
            filename,
            loan_type,
            kind
        )

    elapsed = time.perf_counter() - start

    print("\n" + "=" * 60)
    print("TOTAL PROCESSED:", total)
    print(f"TOTAL TIME: {elapsed:.2f} seconds")
    print(f"RECORDS PER SECOND: {total / elapsed:.2f}")


if __name__ == "__main__":
    main()