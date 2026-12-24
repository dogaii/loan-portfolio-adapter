import csv
import io

import pytest

from bank_api.csv_reader import (
    iter_csv_records,
    CSVFormatError,
)
from bank_api.schemas import EXPECTED_HEADERS


def make_csv(headers, rows):
    output = io.StringIO()

    writer = csv.writer(
        output,
        delimiter=";"
    )

    writer.writerow(headers)
    writer.writerows(rows)

    return io.BytesIO(
        output.getvalue().encode("utf-8")
    )


HEADERS = sorted(
    EXPECTED_HEADERS[("RETAIL", "LOAN")]
)

def test_valid_csv():
    source = make_csv(
        HEADERS,
        [["test"] * len(HEADERS)]
    )

    records = list(
        iter_csv_records(source, "RETAIL", "LOAN")
    )

    assert len(records) == 1
    assert records[0][0] == 1
    assert records[0][1] == {
        field: "test" for field in HEADERS
    }


def test_reordered_columns():
    headers = list(reversed(HEADERS))

    source = make_csv(
        headers,
        [headers]
    )

    records = list(
        iter_csv_records(source, "RETAIL", "LOAN")
    )

    assert records[0][1] == {
        field: field for field in HEADERS
    }


def test_utf8_bom():
    source = make_csv(
        HEADERS,
        [["test"] * len(HEADERS)]
    )

    source = io.BytesIO(
        b"\xef\xbb\xbf" + source.getvalue()
    )

    records = list(
        iter_csv_records(source, "RETAIL", "LOAN")
    )

    assert len(records) == 1

def test_missing_header():
    source = io.BytesIO(b"")

    with pytest.raises(
        CSVFormatError,
        match="CSV header is missing"
    ):
        list(
            iter_csv_records(source, "RETAIL", "LOAN")
        )


def test_duplicate_columns():
    headers = HEADERS + [HEADERS[0]]

    source = make_csv(headers, [])

    with pytest.raises(
        CSVFormatError,
        match="Duplicate CSV columns"
    ):
        list(
            iter_csv_records(source, "RETAIL", "LOAN")
        )


def test_missing_column():
    source = make_csv(HEADERS[:-1], [])

    with pytest.raises(
        CSVFormatError,
        match="CSV columns do not match schema"
    ):
        list(
            iter_csv_records(source, "RETAIL", "LOAN")
        )


@pytest.mark.parametrize("difference", [-1, 1])
def test_invalid_column_count(difference):
    source = make_csv(
        HEADERS,
        [["test"] * (len(HEADERS) + difference)]
    )

    with pytest.raises(
        CSVFormatError,
        match="Invalid column count"
    ):
        list(
            iter_csv_records(source, "RETAIL", "LOAN")
        )


def test_invalid_encoding():
    source = io.BytesIO(b"\xff\xfe\xff")

    with pytest.raises(
        CSVFormatError,
        match="CSV must use UTF-8 encoding"
    ):
        list(
            iter_csv_records(source, "RETAIL", "LOAN")
        )


def test_malformed_csv():
    header = ";".join(HEADERS).encode("utf-8")

    source = io.BytesIO(
        header + b'\n"unclosed quote'
    )

    with pytest.raises(
        CSVFormatError,
        match="Malformed CSV file"
    ):
        list(
            iter_csv_records(source, "RETAIL", "LOAN")
        )