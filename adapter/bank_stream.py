"""Read a published portfolio a page at a time, without warehouse writes.

From the project root, run python -m adapter.bank_stream BANK001 COMMERCIAL
"""

import argparse
from collections import Counter
from collections.abc import Iterator

from .bank_client import BankClient, BankClientError, BankPage, BankSnapshot


def iter_snapshot_pages(
    bank: BankClient,
    snapshot: BankSnapshot,
    *,
    page_size: int = 500,
) -> Iterator[BankPage]:
    """Yield loan pages, then payment pages, using one fixed source version."""
    for kind, expected in (
        ("LOAN", snapshot.loan_count),
        ("PAYMENT", snapshot.payment_count),
    ):
        # Each file starts at row 1 and has its own cursor.
        after = 0
        received = 0
        while True:
            page = bank.fetch_page(snapshot, kind, after=after, limit=page_size)
            received += len(page.records)
            cursor = page.next_cursor

            # BankClient checks the response identity and each row number.
            # Check the running count before handing off the page.
            if cursor is None:
                if received != expected:
                    raise BankClientError(
                        f"{kind}: expected {expected} rows, received {received}."
                    )
            elif cursor <= after or cursor != received or received >= expected:
                raise BankClientError(f"{kind}: inconsistent pagination.")

            yield page

            if cursor is None:
                break
            after = cursor


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Check a bank snapshot by counting rows."
    )
    parser.add_argument("tenant_id")
    parser.add_argument("loan_type", choices=("COMMERCIAL", "RETAIL"))
    parser.add_argument("--page-size", type=int, default=500)
    args = parser.parse_args()

    counts = Counter()
    pages = Counter()
    try:
        with BankClient(args.tenant_id) as bank:
            # Fetch metadata once, even if a newer version arrives while reading.
            snapshot = bank.latest(args.loan_type)
            for page in iter_snapshot_pages(bank, snapshot, page_size=args.page_size):
                counts[page.kind] += len(page.records)
                pages[page.kind] += 1
    except BankClientError as error:
        parser.exit(1, f"Bank read failed: {error}\n")

    print(f"{snapshot.tenant_id} {snapshot.loan_type} v{snapshot.version}")
    for kind, total in (
        ("LOAN", snapshot.loan_count),
        ("PAYMENT", snapshot.payment_count),
    ):
        print(f"{kind}: {counts[kind]}/{total} | pages: {pages[kind]}")
    print(f"Total: {sum(counts.values())}")


if __name__ == "__main__":
    main()
