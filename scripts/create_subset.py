import argparse
import csv
from pathlib import Path


def create_subset(loan_type, count):
    base = Path(__file__).resolve().parent.parent / "local_data"
    prefix = loan_type.lower()

    output = base / "subsets" / f"{prefix}_{count}"
    output.mkdir(parents=True, exist_ok=True)

    selected_ids = set()

    with (
        (base / f"{prefix}_credit_masked.csv").open(
            encoding="utf-8-sig", newline=""
        ) as source,
        (output / "loans.csv").open(
            "w", encoding="utf-8", newline=""
        ) as target
    ):
        reader = csv.DictReader(source, delimiter=";")
        writer = csv.DictWriter(
            target,
            fieldnames=reader.fieldnames,
            delimiter=";"
        )

        writer.writeheader()

        for row in reader:
            if len(selected_ids) == count:
                break

            selected_ids.add(row["loan_account_number"])
            writer.writerow(row)

    if len(selected_ids) != count:
        raise ValueError("Not enough loans in source file")

    payment_count = 0

    with (
        (base / f"{prefix}_payment_plan_masked.csv").open(
            encoding="utf-8-sig", newline=""
        ) as source,
        (output / "payments.csv").open(
            "w", encoding="utf-8", newline=""
        ) as target
    ):
        reader = csv.DictReader(source, delimiter=";")
        writer = csv.DictWriter(
            target,
            fieldnames=reader.fieldnames,
            delimiter=";"
        )

        writer.writeheader()

        for row in reader:
            if row["loan_account_number"] in selected_ids:
                writer.writerow(row)
                payment_count += 1

    print("Loans:", len(selected_ids))
    print("Payments:", payment_count)
    print("Output:", output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "loan_type",
        choices=["RETAIL", "COMMERCIAL"]
    )

    parser.add_argument("count", type=int)

    args = parser.parse_args()

    if args.count <= 0:
        parser.error("count must be positive")

    create_subset(args.loan_type, args.count)