"""Offline tests for the bank client, pagination and Python processing loop.

Use the real adapter code with synthetic HTTP and Rust responses. No keys,
running services, CSV files, Rust binary or database are needed.
"""

import io
import json
from contextlib import redirect_stdout
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import parse_qsl, urlsplit

import requests

from adapter import bank_client
from adapter.bank_client import BankClient, BankClientError
from adapter.bank_pipeline import PipelineError, check_snapshot, iter_processed_batches


def page(kind, numbers, cursor=None):
    return {
        "tenant_id": "BANK001",
        "loan_type": "COMMERCIAL",
        "version": 2,
        "kind": kind,
        "total_count": 3 if kind == "LOAN" else 1,
        "records": [
            {"row_number": n, "data": {"loan_account_number": f"DEMO_{n}"}}
            for n in numbers
        ],
        "next_cursor": cursor,
    }


def valid_results(inputs):
    return [
        {"row_number": row["row_number"], "status": "VALID", "data": row["data"]}
        for row in inputs
    ]


class TestBankPipeline(TestCase):
    def setUp(self):
        self.metadata = {
            "tenant_id": "BANK001",
            "loan_type": "COMMERCIAL",
            "version": 2,
            "loan_count": 3,
            "payment_count": 1,
            "bare_rate_unit": "FRACTION",
            "published_at": "2026-12-24T13:38:08Z",
        }
        self.pages = [page("LOAN", [1, 2], 2), page("LOAN", [3]), page("PAYMENT", [1])]
        self.queries = []
        self.status = 200
        self.processor = Mock(spec=["process_batch"])
        self.processor.process_batch.side_effect = valid_results
        self.enterContext(
            patch.object(bank_client, "BANK_ORIGIN", "https://bank.invalid")
        )
        self.enterContext(
            patch.object(bank_client, "_read_key", return_value="test-only")
        )
        self.enterContext(
            patch.object(requests.Session, "send", side_effect=self.reply)
        )
        self.bank = self.enterContext(BankClient("BANK001"))
        self.snapshot = self.bank.latest("COMMERCIAL")

    def reply(self, request, **options):
        url = urlsplit(request.url)
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.headers["X-API-Key"], "test-only")
        self.assertIs(options["allow_redirects"], False)
        self.assertIsNotNone(options["timeout"])
        query = dict(parse_qsl(url.query))
        self.assertEqual(query["tenant_id"], "BANK001")
        self.assertEqual(query["loan_type"], "COMMERCIAL")
        self.queries.append(query)
        if url.path == "/bank/api/latest":
            body = self.metadata
        else:
            self.assertEqual(url.path, "/bank/api/data")
            body = self.pages.pop(0)
        response = requests.Response()
        response.status_code = self.status
        response.raw = io.BytesIO(json.dumps(body).encode())
        return response

    def batches(self):
        return iter_processed_batches(
            self.bank, self.snapshot, self.processor, page_size=2
        )

    def report(self):
        output = io.StringIO()
        with redirect_stdout(output):
            passed = check_snapshot(
                self.bank, self.snapshot, self.processor, page_size=2
            )
        return passed, output.getvalue()

    def test_one_version_is_used_even_when_a_new_version_is_published(self):
        stream = self.batches()
        first = next(stream)
        self.assertEqual(len(self.queries), 2)  # Metadata and just one data page.
        self.metadata["version"] = 3
        batches = [first, *stream]
        self.assertEqual(
            [(b.kind, [r["row_number"] for r in b.rows]) for b in batches],
            [("LOAN", [1, 2]), ("LOAN", [3]), ("PAYMENT", [1])],
        )
        self.assertEqual(
            [(q["kind"], q["version"], q.get("after", "0")) for q in self.queries[1:]],
            [("LOAN", "2", "0"), ("LOAN", "2", "2"), ("PAYMENT", "2", "0")],
        )
        calls = self.processor.process_batch.call_args_list
        for call, batch, query in zip(calls, batches, self.queries[1:], strict=True):
            self.assertEqual(query["limit"], "2")
            for row in call.args[0]:
                self.assertEqual(row["bare_rate_unit"], "FRACTION")
                self.assertEqual(row["loan_type"], "COMMERCIAL")
                self.assertEqual(row["kind"], batch.kind)
                expected = f"DEMO_{row['row_number']}"
                self.assertEqual(row["data"]["loan_account_number"], expected)

    def test_other_tenant_is_rejected_before_sending_a_request(self):
        other = replace(self.snapshot, tenant_id="BANK002")
        with self.assertRaises(BankClientError):
            self.bank.fetch_page(other, "LOAN")
        self.assertEqual(len(self.queries), 1)

    def test_another_banks_rows_never_reach_the_processor(self):
        self.pages[0]["tenant_id"] = "BANK002"
        with self.assertRaises(BankClientError):
            next(self.batches())
        self.processor.process_batch.assert_not_called()

    def test_second_page_from_a_different_version_stops_the_run(self):
        self.pages[1]["version"] = 3
        stream = self.batches()
        next(stream)
        with self.assertRaises(BankClientError):
            next(stream)
        self.assertEqual(self.processor.process_batch.call_count, 1)

    def test_premature_end_does_not_count_as_success(self):
        self.pages[0]["next_cursor"] = None
        with self.assertRaises(BankClientError):
            self.report()
        self.processor.process_batch.assert_not_called()

    def test_skipped_or_repeated_row_is_rejected(self):
        for numbers in ([1, 3], [1, 1]):
            with self.subTest(numbers=numbers):
                self.pages = [page("LOAN", numbers, 2)]
                with self.assertRaises(BankClientError):
                    next(self.batches())
        self.processor.process_batch.assert_not_called()

    def test_cursor_cannot_go_back_to_the_start(self):
        self.pages[0]["next_cursor"] = 0
        with self.assertRaises(BankClientError):
            next(self.batches())
        self.processor.process_batch.assert_not_called()

    def test_forbidden_response_hides_body_and_key(self):
        self.status = 403
        self.pages = [{"detail": "DEMO_1 test-only"}]
        with self.assertRaises(BankClientError) as error:
            next(self.batches())
        self.assertEqual(error.exception.status_code, 403)
        self.assertNotIn("DEMO_1", str(error.exception))
        self.assertNotIn("test-only", str(error.exception))
        self.assertEqual(len(self.queries), 2)

    def test_empty_loan_file_stops_before_fetching_rows(self):
        self.snapshot = replace(self.snapshot, loan_count=0)
        with self.assertRaises(PipelineError):
            self.report()
        self.assertEqual(len(self.queries), 1)
        self.processor.process_batch.assert_not_called()

    def test_incomplete_processor_result_is_rejected(self):
        self.processor.process_batch.side_effect = lambda rows: valid_results(rows)[:-1]
        with self.assertRaises(PipelineError):
            next(self.batches())

    def test_reordered_processor_results_are_rejected(self):
        def reverse_rows(inputs):
            return reversed(valid_results(inputs))

        self.processor.process_batch.side_effect = reverse_rows
        with self.assertRaises(PipelineError):
            next(self.batches())

    def test_two_warnings_on_one_row_do_not_reject_the_snapshot(self):
        def warn(inputs):
            results = valid_results(inputs)
            if inputs[0]["kind"] == "PAYMENT":
                results[0]["warnings"] = [{"code": "DEMO_A"}, {"code": "DEMO_B"}]
            return results

        self.processor.process_batch.side_effect = warn
        passed, text = self.report()
        self.assertTrue(passed)
        self.assertIn("Warnings: 2 | affected rows: 1", text)
        self.assertIn("DEMO_A: 1", text)
        self.assertIn("DEMO_B: 1", text)
        self.assertIn("Errors: 0", text)
        self.assertIn("Total: 4", text)
        self.assertNotIn("DEMO_1", text)
        self.assertNotIn("test-only", text)

    def test_invalid_loan_fails_validation_but_payments_are_still_counted(self):
        def invalidate(inputs):
            results = valid_results(inputs)
            if inputs[0]["kind"] == "LOAN" and inputs[0]["row_number"] == 1:
                results[0] = {
                    "row_number": 1,
                    "status": "INVALID",
                    "errors": [{"code": "BAD_DATE", "message": "DEMO_1"}],
                }
            return results

        self.processor.process_batch.side_effect = invalidate
        passed, text = self.report()
        self.assertFalse(passed)
        self.assertIn("LOAN: valid=2 invalid=1", text)
        self.assertIn("PAYMENT: valid=1 invalid=0", text)
        self.assertIn("BAD_DATE: 1", text)
        self.assertNotIn("DEMO_1", text)
