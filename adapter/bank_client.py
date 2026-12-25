"""Read metadata and individual pages of a published bank snapshot."""

import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from time import sleep

import requests


KEY_DIR = Path(__file__).resolve().parents[1] / "local_data" / "bank_api_keys"
BANK_ORIGIN = os.environ.get("BANK_API_ORIGIN", "http://127.0.0.1:8001").rstrip("/")
_TRANSIENT_STATUSES = {408, 429, 500, 502, 503, 504}
_RETRY_DELAYS = (0.5, 1.0)
_MAX_RETRY_AFTER = 5


class BankClientError(RuntimeError):
    """An error safe to report without the API key or response body."""

    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class BankSnapshot:
    tenant_id: str
    loan_type: str
    version: int
    loan_count: int
    payment_count: int
    bare_rate_unit: str
    published_at: datetime


@dataclass(frozen=True, slots=True)
class BankPage:
    tenant_id: str
    loan_type: str
    version: int
    kind: str
    total_count: int
    next_cursor: int | None
    records: list[dict] = field(repr=False)


def _read_key(tenant_id: str) -> str:
    if not isinstance(tenant_id, str) or not re.fullmatch(r"BANK[0-9]{3}", tenant_id):
        raise BankClientError("Invalid bank identifier.")
    try:
        key = (KEY_DIR / f"{tenant_id}.key").read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        raise BankClientError("Cannot read the bank API key.") from None
    if not key or not key.isprintable() or " " in key:
        raise BankClientError("Invalid bank API key file.")
    return key


def _parse_snapshot(data: object, tenant_id: str, loan_type: str) -> BankSnapshot:
    if not isinstance(data, dict):
        raise BankClientError("Expected a bank metadata object.")
    if data.get("tenant_id") != tenant_id or data.get("loan_type") != loan_type:
        raise BankClientError("The bank returned a different portfolio.")

    for field, minimum in (("version", 1), ("loan_count", 0), ("payment_count", 0)):
        value = data.get(field)
        # JSON booleans must not pass as integer counts.
        if type(value) is not int or value < minimum:
            raise BankClientError(f"Invalid bank metadata field: {field}.")

    if data.get("bare_rate_unit") not in ("PERCENT_POINTS", "FRACTION"):
        raise BankClientError("Unknown bank rate unit.")
    try:
        published = datetime.fromisoformat(data.get("published_at"))
    except (TypeError, ValueError):
        raise BankClientError("Invalid bank publication date.") from None
    if published.tzinfo is None:
        raise BankClientError("Bank publication date has no time zone.")

    return BankSnapshot(
        tenant_id=tenant_id,
        loan_type=loan_type,
        version=data["version"],
        loan_count=data["loan_count"],
        payment_count=data["payment_count"],
        bare_rate_unit=data["bare_rate_unit"],
        published_at=published,
    )


def _parse_page(
    data: object, snapshot: BankSnapshot, kind: str, after: int, limit: int
) -> BankPage:
    if not isinstance(data, dict):
        raise BankClientError("Expected a bank page object.")

    total = snapshot.loan_count if kind == "LOAN" else snapshot.payment_count
    if (
        data.get("tenant_id") != snapshot.tenant_id
        or data.get("loan_type") != snapshot.loan_type
        or type(data.get("version")) is not int
        or data["version"] != snapshot.version
        or data.get("kind") != kind
        or type(data.get("total_count")) is not int
        or data["total_count"] != total
    ):
        raise BankClientError("Bank page does not match the requested snapshot.")

    rows = data.get("records")
    if not isinstance(rows, list) or len(rows) > min(limit, total - after):
        raise BankClientError("Invalid bank page size.")
    if not rows and after < total:
        raise BankClientError("Bank page is empty before the end of the snapshot.")

    # Row numbers start at 1 for each file. Reject skipped or repeated rows.
    for expected, row in enumerate(rows, start=after + 1):
        if (
            not isinstance(row, dict)
            or type(row.get("row_number")) is not int
            or row["row_number"] != expected
        ):
            raise BankClientError("Bank rows are missing, repeated or out of order.")
        raw = row.get("data")
        if not isinstance(raw, dict) or not all(
            isinstance(value, str) for value in raw.values()
        ):
            raise BankClientError("Invalid raw bank record.")

    end = after + len(rows)
    if "next_cursor" not in data:
        raise BankClientError("Bank page is missing its cursor.")
    cursor = data["next_cursor"]
    if end == total:
        if cursor is not None:
            raise BankClientError("Unexpected cursor on the final bank page.")
    elif type(cursor) is not int or cursor != end:
        raise BankClientError("Bank cursor does not match the last row.")

    return BankPage(
        tenant_id=snapshot.tenant_id,
        loan_type=snapshot.loan_type,
        version=snapshot.version,
        kind=kind,
        total_count=total,
        next_cursor=cursor,
        records=rows,
    )


class BankClient:
    """Use one client per authorized tenant. Never take a bank key from a request."""

    def __init__(self, tenant_id: str):
        key = _read_key(tenant_id)
        self._tenant_id = tenant_id
        self._http = requests.Session()
        self._http.trust_env = False
        self._http.headers.update({"X-API-Key": key, "Accept": "application/json"})

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self._http.close()

    def _get_json(self, endpoint: str, params: dict) -> object:
        """Retry only the current GET, keeping its tenant, version and cursor."""
        url = f"{BANK_ORIGIN}/bank/api/{endpoint}"
        query = {**params, "tenant_id": self._tenant_id}

        # Each delay follows a failed attempt. None marks the final attempt.
        for delay in (*_RETRY_DELAYS, None):
            retry_after = None
            try:
                with self._http.get(
                    url, params=query, timeout=(3, 15), allow_redirects=False
                ) as response:
                    status = response.status_code
                    if status == 200:
                        return response.json()
                    error = BankClientError(
                        f"Bank API returned HTTP {status}.", status_code=status
                    )
                    if status not in _TRANSIENT_STATUSES:
                        raise error
                    retry_after = response.headers.get("Retry-After")
            except requests.exceptions.SSLError:
                # TLS errors are also ConnectionErrors. Do not retry them.
                raise BankClientError("Bank API TLS check failed.") from None
            except requests.Timeout:
                error = BankClientError("Bank API request timed out.")
            except (requests.ConnectionError, requests.exceptions.ChunkedEncodingError):
                error = BankClientError("Bank API connection failed.")
            except requests.exceptions.JSONDecodeError:
                raise BankClientError("Invalid JSON from the bank API.") from None
            except requests.RequestException:
                raise BankClientError("Bank API request failed.") from None

            if delay is None:
                raise error
            if retry_after is not None:
                # Honor short waits. Stop on long or unrecognized instructions
                # instead of sending another request earlier than permitted.
                seconds = retry_after.strip()
                if not re.fullmatch(r"[0-9]{1,3}", seconds):
                    raise error
                if int(seconds) > _MAX_RETRY_AFTER:
                    raise error
                delay = max(delay, int(seconds))
            sleep(delay)

    def latest(self, loan_type: str) -> BankSnapshot:
        """Read the current version once before fetching either file."""
        if loan_type not in ("RETAIL", "COMMERCIAL"):
            raise BankClientError("Invalid loan type.")
        data = self._get_json("latest", {"loan_type": loan_type})
        return _parse_snapshot(data, self._tenant_id, loan_type)

    def fetch_page(
        self,
        snapshot: BankSnapshot,
        kind: str,
        *,
        after: int = 0,
        limit: int = 1000,
    ) -> BankPage:
        """Read a page of LOAN or PAYMENT rows for exactly the given version."""
        if (
            not isinstance(snapshot, BankSnapshot)
            or snapshot.tenant_id != self._tenant_id
        ):
            raise BankClientError("Snapshot does not belong to this bank.")
        if snapshot.loan_type not in ("RETAIL", "COMMERCIAL"):
            raise BankClientError("Invalid loan type.")
        if type(snapshot.version) is not int or snapshot.version < 1:
            raise BankClientError("Invalid snapshot version.")
        if kind not in ("LOAN", "PAYMENT"):
            raise BankClientError("Invalid record kind.")
        total = snapshot.loan_count if kind == "LOAN" else snapshot.payment_count
        if type(after) is not int or not 0 <= after <= total:
            raise BankClientError("Invalid bank page cursor.")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise BankClientError("Page size must be between 1 and 1000.")

        params = {
            "loan_type": snapshot.loan_type,
            "version": snapshot.version,
            "kind": kind,
            "limit": limit,
        }
        if after:
            params["after"] = after
        data = self._get_json("data", params)
        return _parse_page(data, snapshot, kind, after, limit)
