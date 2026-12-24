import csv
import io

from bank_api.schemas import EXPECTED_HEADERS


class CSVFormatError(ValueError):
    pass


def iter_csv_records(binary_file, loan_type, kind):
    expected = EXPECTED_HEADERS[(loan_type, kind)]

    text_file = io.TextIOWrapper(
        binary_file,
        encoding="utf-8-sig",
        newline=""
    )

    try:
        reader = csv.reader(
            text_file,
            delimiter=";",
            strict=True
        )

        headers = next(reader, None)

        if not headers:
            raise CSVFormatError("CSV header is missing")

        if len(headers) != len(set(headers)):
            raise CSVFormatError("Duplicate CSV columns")

        if set(headers) != expected:
            raise CSVFormatError("CSV columns do not match schema")

        for row_number, values in enumerate(reader, start=1):

            if len(values) != len(headers):
                raise CSVFormatError(
                    f"Invalid column count at record {row_number}"
                )

            yield row_number, dict(zip(headers, values))

    except UnicodeDecodeError:
        raise CSVFormatError("CSV must use UTF-8 encoding")

    except csv.Error:
        raise CSVFormatError("Malformed CSV file")

    finally:
        text_file.detach()