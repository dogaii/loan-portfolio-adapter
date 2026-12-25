"""Stream a bank snapshot through Rust and report field validation totals.

Read-only check from the project root:
    python -m adapter.bank_pipeline BANK001 COMMERCIAL
"""

import argparse
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field

from .bank_client import BankClient, BankClientError, BankSnapshot
from .bank_stream import iter_snapshot_pages
from .normalizers.rust_processor import RustProcessor, RustProcessorError


class PipelineError(RuntimeError):
    """The source or the processor returned an unusable batch."""


@dataclass(frozen=True, slots=True)
class ProcessedBatch:
    snapshot: BankSnapshot
    kind: str
    rows: tuple[dict, ...] = field(repr=False)


def _codes(issues: list) -> Iterator[str]:
    """Only expose structured issue codes, never raw values or free text."""
    if not isinstance(issues, list):
        raise PipelineError("Invalid issue list from Rust.")
    for issue in issues:
        code = issue.get("code") if isinstance(issue, dict) else issue
        if not isinstance(code, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", code):
            raise PipelineError("Invalid issue code from Rust.")
        yield code


def iter_processed_batches(
    bank: BankClient,
    snapshot: BankSnapshot,
    processor: RustProcessor,
    *,
    page_size: int = 500,
) -> Iterator[ProcessedBatch]:
    """Keep the bank version and rate unit fixed for both files."""
    if snapshot.loan_count == 0:
        raise PipelineError("The snapshot contains no loans.")

    for page in iter_snapshot_pages(bank, snapshot, page_size=page_size):
        if not page.records:
            continue

        # Explicitly send only the fields the Rust protocol expects.
        inputs = [
            {
                "row_number": row["row_number"],
                "loan_type": snapshot.loan_type,
                "kind": page.kind,
                "bare_rate_unit": snapshot.bare_rate_unit,
                "data": row["data"],
            }
            for row in page.records
        ]
        results = tuple(processor.process_batch(inputs))
        if len(results) != len(inputs):
            raise PipelineError("Rust returned a different number of rows.")

        for raw, result in zip(inputs, results, strict=True):
            if (
                not isinstance(result, dict)
                or type(result.get("row_number")) is not int
                or result["row_number"] != raw["row_number"]
            ):
                raise PipelineError("Rust output row numbers do not match.")
            if result.get("status") == "VALID":
                if not isinstance(result.get("data"), dict) or result.get("errors"):
                    raise PipelineError("Malformed valid result from Rust.")
            elif result.get("status") == "INVALID":
                if not result.get("errors"):
                    raise PipelineError("Missing error details for an invalid row.")
            else:
                raise PipelineError("Unknown Rust result status.")

        yield ProcessedBatch(snapshot, page.kind, results)


def check_snapshot(
    bank: BankClient, snapshot: BankSnapshot, processor: RustProcessor, page_size: int
) -> bool:
    """Count every result without storing rows or publishing a portfolio."""
    valid = Counter()
    invalid = Counter()
    warnings = Counter()
    errors = Counter()
    warned_rows = 0

    for batch in iter_processed_batches(bank, snapshot, processor, page_size=page_size):
        for result in batch.rows:
            if result["status"] == "VALID":
                valid[batch.kind] += 1
            else:
                invalid[batch.kind] += 1
                errors.update(_codes(result["errors"]))

            issues = result.get("warnings", [])
            warnings.update(_codes(issues))
            if issues:
                warned_rows += 1

    expected = {"LOAN": snapshot.loan_count, "PAYMENT": snapshot.payment_count}
    for kind, count in expected.items():
        if valid[kind] + invalid[kind] != count:
            raise PipelineError(f"Processed {kind} count differs from the bank total.")

    print(f"{snapshot.tenant_id} {snapshot.loan_type} v{snapshot.version}")
    for kind in expected:
        print(f"{kind}: valid={valid[kind]} invalid={invalid[kind]}")
    print(f"Total: {valid.total() + invalid.total()}")
    print(f"Errors: {errors.total()}")
    for code, count in sorted(errors.items()):
        print(f"  {code}: {count}")
    print(f"Warnings: {warnings.total()} | affected rows: {warned_rows}")
    for code, count in sorted(warnings.items()):
        print(f"  {code}: {count}")
    return invalid.total() == 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate bank rows without writing.")
    parser.add_argument("tenant_id")
    parser.add_argument("loan_type", choices=("RETAIL", "COMMERCIAL"))
    parser.add_argument("--page-size", type=int, default=500)
    args = parser.parse_args()

    try:
        with BankClient(args.tenant_id) as bank:
            snapshot = bank.latest(args.loan_type)
            passed = check_snapshot(bank, snapshot, RustProcessor(), args.page_size)
    except (BankClientError, PipelineError) as error:
        parser.exit(1, f"Validation stopped: {error}\n")
    except (RustProcessorError, OSError):
        parser.exit(1, "Rust processing failed. Check the release build and wrapper.\n")

    if not passed:
        parser.exit(2, "Field validation found invalid rows.\n")


if __name__ == "__main__":
    main()
