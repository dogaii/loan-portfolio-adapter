"""Exercise bank GET retries with no network access, secrets or real sleeps."""

import io
import json
from unittest import TestCase
from unittest.mock import call, patch
from urllib.parse import parse_qsl, urlsplit

import requests

from adapter import bank_client
from adapter.bank_client import BankClient, BankClientError
from adapter.bank_stream import iter_snapshot_pages


PORTFOLIO = {"tenant_id": "BANK001", "loan_type": "COMMERCIAL", "version": 2}


def reply(status, body=None, *, retry_after=None):
    response = requests.Response()
    response.status_code = status
    if retry_after is not None:
        response.headers["Retry-After"] = retry_after
    payload = body if isinstance(body, bytes) else json.dumps(body).encode()
    response.raw = io.BytesIO(payload)
    return response


def metadata():
    return reply(
        200,
        {
            **PORTFOLIO,
            "loan_count": 2,
            "payment_count": 1,
            "bare_rate_unit": "PERCENT_POINTS",
            "published_at": "2026-12-24T13:38:08Z",
        },
    )


def page(kind, row_number, cursor=None):
    return reply(
        200,
        {
            **PORTFOLIO,
            "kind": kind,
            "total_count": 2 if kind == "LOAN" else 1,
            "records": [{"row_number": row_number, "data": {"id": "demo"}}],
            "next_cursor": cursor,
        },
    )


class TestBankRetries(TestCase):
    def setUp(self):
        self.enterContext(
            patch.object(bank_client, "BANK_ORIGIN", "https://bank.invalid")
        )
        self.enterContext(
            patch.object(bank_client, "_read_key", return_value="demo-key")
        )
        self.send = self.enterContext(patch.object(requests.Session, "send"))
        self.sleep = self.enterContext(patch.object(bank_client, "sleep"))
        self.bank = self.enterContext(BankClient("BANK001"))

    def test_retry_only_the_failed_page_without_replaying_rows(self):
        self.send.side_effect = [
            metadata(),
            page("LOAN", 1, cursor=1),
            requests.ReadTimeout(),
            reply(503),
            page("LOAN", 2),
            page("PAYMENT", 1),
        ]
        snapshot = self.bank.latest("COMMERCIAL")
        pages = iter_snapshot_pages(self.bank, snapshot, page_size=1)
        rows = [(p.kind, row["row_number"]) for p in pages for row in p.records]
        self.assertEqual(rows, [("LOAN", 1), ("LOAN", 2), ("PAYMENT", 1)])
        self.assertEqual(self.send.call_count, 6)
        self.assertEqual(self.sleep.call_args_list, [call(0.5), call(1.0)])
        for attempt in self.send.call_args_list[2:5]:
            request = attempt.args[0]
            url = urlsplit(request.url)
            self.assertEqual(request.method, "GET")
            self.assertEqual(url.path, "/bank/api/data")
            self.assertEqual(request.headers["X-API-Key"], "demo-key")
            self.assertIs(attempt.kwargs["allow_redirects"], False)
            self.assertEqual(
                dict(parse_qsl(url.query)),
                {
                    "tenant_id": "BANK001",
                    "loan_type": "COMMERCIAL",
                    "version": "2",
                    "kind": "LOAN",
                    "after": "1",
                    "limit": "1",
                },
            )

    def test_metadata_recovers_after_a_connection_drop(self):
        self.send.side_effect = [requests.ConnectionError(), metadata()]
        self.assertEqual(self.bank.latest("COMMERCIAL").version, 2)
        self.assertEqual(self.send.call_count, 2)
        self.sleep.assert_called_once_with(0.5)

    def test_repeated_server_errors_stop_at_three_attempts(self):
        self.send.side_effect = [reply(502), reply(503), reply(504)]
        with self.assertRaises(BankClientError) as error:
            self.bank.latest("COMMERCIAL")
        self.assertEqual(error.exception.status_code, 504)
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual(self.sleep.call_args_list, [call(0.5), call(1.0)])

    def test_timeouts_stop_without_disclosing_transport_details(self):
        self.send.side_effect = [requests.Timeout("demo-key") for _ in range(3)]
        with self.assertRaises(BankClientError) as error:
            self.bank.latest("COMMERCIAL")
        self.assertNotIn("demo-key", str(error.exception))
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual(self.sleep.call_count, 2)

    def test_authentication_failure_is_final(self):
        self.send.side_effect = [reply(401, {"detail": "demo-key"})]
        with self.assertRaises(BankClientError) as error:
            self.bank.latest("COMMERCIAL")
        self.assertEqual(error.exception.status_code, 401)
        self.assertNotIn("demo-key", str(error.exception))
        self.send.assert_called_once()
        self.sleep.assert_not_called()

    def test_tls_failure_is_final(self):
        self.send.side_effect = [requests.exceptions.SSLError("demo-key")]
        with self.assertRaises(BankClientError) as error:
            self.bank.latest("COMMERCIAL")
        self.assertNotIn("demo-key", str(error.exception))
        self.send.assert_called_once()
        self.sleep.assert_not_called()

    def test_invalid_json_is_final(self):
        self.send.side_effect = [reply(200, b"{broken")]
        with self.assertRaises(BankClientError):
            self.bank.latest("COMMERCIAL")
        self.send.assert_called_once()
        self.sleep.assert_not_called()

    def test_short_retry_after_is_respected(self):
        self.send.side_effect = [reply(429, retry_after="2"), metadata()]
        self.assertEqual(self.bank.latest("COMMERCIAL").version, 2)
        self.sleep.assert_called_once_with(2)

    def test_long_retry_after_stops_without_an_early_request(self):
        self.send.side_effect = [reply(503, retry_after="120")]
        with self.assertRaises(BankClientError) as error:
            self.bank.latest("COMMERCIAL")
        self.assertEqual(error.exception.status_code, 503)
        self.send.assert_called_once()
        self.sleep.assert_not_called()
