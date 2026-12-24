"""Exercise the release Rust processor with synthetic payment rows."""

import json

import pytest

from adapter.normalizers.rust_processor import RustProcessor, RustProcessorError


def _payment(row_number, scheduled_date):
    return {
        "row_number": row_number,
        "loan_type": "COMMERCIAL",
        "kind": "PAYMENT",
        "bare_rate_unit": "PERCENT_POINTS",
        "data": {
            "loan_account_number": f"TEST_{row_number:03d}",
            "installment_number": "1",
            "actual_payment_date": "",
            "scheduled_payment_date": scheduled_date,
            "installment_amount": "100",
            "principal_component": "80",
            "interest_component": "15",
            "kkdf_component": "2",
            "bsmv_component": "3",
            "installment_status": "A",
            "remaining_principal": "500",
            "remaining_interest": "50",
            "remaining_kkdf": "5",
            "remaining_bsmv": "5",
        },
    }


def test_invalid_date_does_not_stop_next_payment():
    records = [
        _payment(1, "20250230"),  # February 30 does not exist.
        _payment(2, "20250115"),
    ]

    bad, good = RustProcessor().process_batch(records)

    assert bad["row_number"] == 1
    assert bad["status"] == "INVALID"
    assert [(e["field"], e["code"]) for e in bad["errors"]] == [
        ("scheduled_payment_date", "INVALID_DATE")
    ]

    assert good["row_number"] == 2
    assert good["status"] == "VALID"
    assert good["data"]["loan_account_number"] == "TEST_002"
    assert good["data"]["scheduled_payment_date"] == "2025-01-15"
    assert good["data"]["actual_payment_date"] is None
    assert good["data"]["installment_status"] == "OPEN"
    assert good["warnings"] == []


@pytest.mark.parametrize(
    ("amount", "should_warn"),
    [
        ("99.99", False),
        ("100.01", False),
        ("99.98", True),
        ("100.02", True),
    ],
)
def test_payment_component_warning_threshold(amount, should_warn):
    # Principal, interest, KKDF and BSMV add up to 80 + 15 + 2 + 3 = 100.
    payment = _payment(1, "20250115")
    payment["data"]["installment_amount"] = amount

    (result,) = RustProcessor().process_batch([payment])

    assert result["status"] == "VALID"
    assert result["data"]["installment_amount"] == amount

    if should_warn:
        assert len(result["warnings"]) == 1
        warning = result["warnings"][0]
        code = warning["code"] if isinstance(warning, dict) else warning
        assert code == "PAYMENT_COMPONENT_MISMATCH"
    else:
        assert result["warnings"] == []


def _write_test_processor(path, results, exit_code):
    """Replay synthetic JSON lines through a temporary executable on macOS/Linux."""
    output = "".join(json.dumps(result) + "\n" for result in results)
    path.write_text(
        "#!/bin/sh\n"
        "cat > /dev/null\n"
        "cat <<'OUTPUT'\n"
        f"{output}"
        "OUTPUT\n"
        f"exit {exit_code}\n",
        encoding="utf-8",
    )
    path.chmod(0o700)


@pytest.mark.parametrize(
    ("exit_code", "result_count"),
    [
        pytest.param(17, 2, id="nonzero-exit-with-all-results"),
        pytest.param(0, 1, id="success-with-missing-result"),
    ],
)
def test_processor_rejects_failed_or_incomplete_batch(tmp_path, exit_code, result_count):
    payments = [_payment(1, "20250115"), _payment(2, "20250215")]
    processor = RustProcessor()
    expected = list(processor.process_batch(payments))
    assert [(row["row_number"], row["status"]) for row in expected] == [
        (1, "VALID"),
        (2, "VALID"),
    ]

    # Check the replay works before changing either the exit code or row count.
    stub = tmp_path / "test-processor"
    _write_test_processor(stub, expected, 0)
    processor.executable = stub
    assert list(processor.process_batch(payments)) == expected

    _write_test_processor(stub, expected[:result_count], exit_code)
    with pytest.raises(RustProcessorError):
        list(processor.process_batch(payments))


def test_processor_rejects_malformed_json(tmp_path):
    stub = tmp_path / "bad-json"
    stub.write_text("#!/bin/sh\ncat >/dev/null\necho '{broken'\n")
    stub.chmod(0o700)

    processor = RustProcessor()
    processor.executable = stub

    with pytest.raises(RustProcessorError):
        list(processor.process_batch([_payment(1, "20250115")]))


def test_processor_timeout(monkeypatch):
    import subprocess

    def simulate_timeout(*args, **kwargs):
        seconds = kwargs.get("timeout")
        assert seconds is not None and seconds > 0
        raise subprocess.TimeoutExpired("rust_processor", seconds)

    monkeypatch.setattr(subprocess, "run", simulate_timeout)

    with pytest.raises(RustProcessorError):
        list(RustProcessor().process_batch([_payment(1, "20250115")]))
