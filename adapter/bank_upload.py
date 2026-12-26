"""Forward one CSV pair to the bank with bounded memory and no POST retries."""

from secrets import token_hex

import requests
from adapter.bank_client import (
    BANK_ORIGIN,
    BankClient,
    BankClientError,
    _parse_snapshot,
)

# The installer resolves these once from the bank's existing multipart contract.
BANK_FIELDS = ("loan_file", "payment_file")
MAX_BYTES = 200_000_000
UNITS = ("PERCENT_POINTS", "FRACTION")


class UploadError(Exception):
    """Fixed messages suitable for a browser."""


class MultipartPair:
    """Give requests a known-length iterable. files= would read both CSVs in full."""

    def __init__(self, portfolio, unit, loans, payments):
        self.boundary = "teamsec-" + token_hex(24)
        self.parts = []
        prefix = "--" + self.boundary + "\r\nContent-Disposition: form-data; "
        for field, value in (
            ("tenant_id", portfolio.tenant_id),
            ("loan_type", portfolio.loan_type),
            ("bare_rate_unit", unit),
        ):
            self.parts.append((prefix + f'name="{field}"\r\n\r\n{value}\r\n').encode("ascii"))
        for field, suffix, upload in zip(
            BANK_FIELDS, ("credit", "payment_plan"), (loans, payments), strict=True
        ):
            name = portfolio.loan_type.lower() + "_" + suffix + ".csv"
            header = (
                prefix + f'name="{field}"; filename="{name}"\r\nContent-Type: text/csv\r\n\r\n'
            )
            self.parts.extend((header.encode("ascii"), upload, b"\r\n"))
        self.parts.append(("--" + self.boundary + "--\r\n").encode("ascii"))

    def __len__(self):
        return sum(len(p) if isinstance(p, bytes) else p.size for p in self.parts)

    def __iter__(self):
        for p in self.parts:
            if isinstance(p, bytes):
                yield p
            else:
                p.seek(0)
                while chunk := p.read(64 * 1024):
                    yield chunk


def latest_or_empty(client, loan_type):
    try:
        return client.latest(loan_type)
    except BankClientError as exc:
        if exc.status_code == 404:
            return None
        raise


def upload_pair(portfolio, *, expected, unit, loans, payments):
    if unit not in UNITS:
        raise UploadError("Choose how to read rates without a unit.")
    for item in (loans, payments):
        if not item or not item.name.lower().endswith(".csv") or not 0 < item.size <= MAX_BYTES:
            raise UploadError("Choose two non-empty CSV files, up to 200 MB each.")
    with BankClient(portfolio.tenant_id) as bank:
        current = latest_or_empty(bank, portfolio.loan_type)
        if str(current.version if current else 0) != expected:
            raise UploadError(
                "The bank version changed. Reload the upload page before submitting."
            )
        route = "update" if current else "upload"
        body = MultipartPair(portfolio, unit, loans, payments)
        try:
            # Reuse the bank-only credential and disabled environment proxies.
            with bank._http.post(
                f"{BANK_ORIGIN}/bank/api/{route}",
                data=body,
                allow_redirects=False,
                headers={"Content-Type": "multipart/form-data; boundary=" + body.boundary},
                timeout=(4, 600),
            ) as response:
                if response.status_code not in (200, 201):
                    if response.status_code in (400, 413, 422):
                        raise UploadError(
                            "Bank rejected the files. Check columns, sizes and CSV format."
                        )
                    raise UploadError(
                        "Bank did not confirm the upload. Check its version before retrying."
                    )
                result = _parse_snapshot(response.json(), portfolio.tenant_id, portfolio.loan_type)
        except (requests.RequestException, BankClientError, OSError, ValueError):
            raise UploadError(
                "Upload result unknown. Check the bank version before retrying."
            ) from None
        if result.version <= (current.version if current else 0) or result.bare_rate_unit != unit:
            raise UploadError("Unexpected bank metadata. Check the source before retrying.")
        return result
