"""Small deterministic fixtures. The real 200 MB run is a separate command."""

from decimal import Decimal
from itertools import islice

import pytest
from adapter.normalizers.rust_processor import RustProcessor
from adapter.warehouse.staging import SOURCES
from scripts import benchmark_csv as bench
from scripts.large_csv import (
    HEADERS,
    LIMIT,
    LOANS,
    PAYMENTS,
    TERM,
    BenchmarkError,
    checked_rows,
    ensure_pair,
    layout,
    write_pair,
)

SMALL = 200_000


def test_headers_cover_the_real_retail_schema():
    for name, kind in ((LOANS, "LOAN"), (PAYMENTS, "PAYMENT")):
        columns = HEADERS[name].split(";")
        assert len(columns) == len(set(columns))
        assert set(columns) == set(SOURCES["RETAIL", kind])


@pytest.mark.parametrize("size", [SMALL, SMALL + 1, 291_188])
def test_exact_byte_counts_preserve_complete_groups(tmp_path, size):
    folder = tmp_path / "input"
    write_pair(folder, size)
    assert (folder / PAYMENTS).stat().st_size == size
    count, _ = layout(size)
    assert sum(1 for _ in checked_rows(folder, LOANS, size)) == count
    assert sum(1 for _ in checked_rows(folder, PAYMENTS, size)) == count * TERM


def test_monetary_totals_and_payment_status(tmp_path):
    folder = tmp_path / "pair"
    write_pair(folder, SMALL)
    stream = checked_rows(folder, PAYMENTS, SMALL)
    for loan in checked_rows(folder, LOANS, SMALL):
        group = list(islice(stream, TERM))
        assert len(group) == TERM
        assert all(row["loan_account_number"] == loan["loan_account_number"] for row in group)
        paid = [row for row in group if row["installment_status"] == "K"]
        assert len(paid) == int(loan["paid_installment_count"]) == 3
        assert all(bool(row["actual_payment_date"]) == (row in paid) for row in group)
        total = sum(Decimal(r["principal_component"]) for r in group)
        assert total == Decimal(loan["original_loan_amount"])
        assert Decimal(paid[-1]["remaining_principal"]) == Decimal(
            loan["outstanding_principal_balance"]
        )
        assert Decimal(group[-1]["remaining_principal"]) == 0
        for row in group:
            components = sum(
                Decimal(row[key])
                for key in (
                    "principal_component",
                    "interest_component",
                    "kkdf_component",
                    "bsmv_component",
                )
            )
            assert components == Decimal(row["installment_amount"])
    assert next(stream, None) is None


def test_dataset_is_reusable_and_edited_files_are_preserved(tmp_path):
    folder = tmp_path / "pair"
    meta, created = ensure_pair(folder, SMALL)
    assert created
    assert ensure_pair(folder, SMALL) == (meta, False)
    path = folder / LOANS
    with path.open("r+b") as file:
        file.write(b"X")
    with pytest.raises(BenchmarkError, match="left unchanged"):
        ensure_pair(folder, SMALL)
    with path.open("rb") as file:
        assert file.read(1) == b"X"


@pytest.mark.parametrize(
    ("original", "bad"),
    [(b"LOAN_000001;1;", b"LOAN_900001;1;"), (b"LOAN_000001;2;", b"LOAN_000001;1;")],
)
def test_wrong_owner_or_duplicate_installment_rejected(tmp_path, original, bad):
    folder = tmp_path / "pair"
    write_pair(folder, SMALL)
    path = folder / PAYMENTS
    with path.open("r+b") as file:
        prefix = file.read(1024)
        assert original in prefix
        file.seek(0)
        file.write(prefix.replace(original, bad, 1))
    with pytest.raises(BenchmarkError, match="mismatch"):
        sum(1 for _ in checked_rows(folder, PAYMENTS, SMALL))


def test_oversized_guard_without_network_or_large_allocations(tmp_path):
    folder = tmp_path / "pair"
    write_pair(folder, SMALL)
    # A sparse extension is sufficient for the small unit test of the size guard.
    with (folder / PAYMENTS).open("rb+") as file:
        file.truncate(LIMIT + 1)
    assert bench.check_size_gate(folder, LIMIT + 1)["decision"] == "rejected"


def test_multipart_stream_and_partial_rust_batches(tmp_path):
    folder = tmp_path / "pair"
    write_pair(folder, SMALL)
    result = bench.check_size_gate(folder, SMALL)
    assert result["decision"] == "accepted"
    assert result["max_chunk"] <= 65536
    assert result["multipart_bytes"] > SMALL + (folder / LOANS).stat().st_size
    counts, warnings = bench.process(folder, SMALL, 500, RustProcessor())
    assert counts["LOAN"]["rows"] == 197
    assert counts["PAYMENT"]["rows"] == 2364
    assert counts["PAYMENT"]["batches"] == 5
    assert warnings == 0


def test_missing_processor_output_does_not_pass(tmp_path):
    folder = tmp_path / "pair"
    write_pair(folder, SMALL)

    class Missing:
        def process_batch(self, rows):
            return []

    with pytest.raises(BenchmarkError, match="output count"):
        bench.process(folder, SMALL, 500, Missing())


def test_limit_layout():
    assert layout(LIMIT)[0] == 198019
    assert layout(LIMIT)[0] * TERM == 2376228
    assert layout(LIMIT + 1)[0] == layout(LIMIT)[0]
    with pytest.raises(BenchmarkError):
        layout(LIMIT + 2)
