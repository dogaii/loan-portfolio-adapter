"""Offline size, stream and optional Rust benchmark. Never open a bank connection."""

import argparse
import json
import os
import platform
import resource
import shutil
import subprocess
import sys
import tempfile
from itertools import batched
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

from adapter import bank_upload
from django.core.files import File
from scripts.large_csv import (
    LIMIT,
    LOANS,
    PAYMENTS,
    BenchmarkError,
    checked_rows,
    ensure_pair,
    require,
    write_pair,
)

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "local_data"
HOME = DATA / "benchmarks"
SIZES = (10_000_000, LIMIT)


def note(message):
    print(message, file=sys.stderr, flush=True)


def peak_mib(who):
    # Darwin reports bytes. Linux reports KiB. The two process maxima are separate.
    peak = resource.getrusage(who).ru_maxrss
    if peak <= 0:
        return None
    return round(peak / (1024**2 if sys.platform == "darwin" else 1024), 2)


class ReachedClient(Exception):
    """Stop at the first line after the adapter's file validation."""


def check_size_gate(folder, target):
    # No credentials are read. The patched constructor prevents all HTTP work.
    portfolio = SimpleNamespace(tenant_id="OFFLINE", loan_type="RETAIL")
    require(bank_upload.MAX_BYTES == LIMIT, "Unexpected adapter file size policy.")
    with (folder / LOANS).open("rb") as a, (folder / PAYMENTS).open("rb") as b:
        loans, payments = File(a, name=LOANS), File(b, name=PAYMENTS)
        require(payments.size == target, "Unexpected file size.")
        with patch.object(bank_upload, "BankClient", side_effect=ReachedClient) as client:
            try:
                bank_upload.upload_pair(
                    portfolio, expected="0", unit="PERCENT_POINTS", loans=loans, payments=payments
                )
            except ReachedClient:
                require(target <= LIMIT, "Oversized file passed the adapter size check.")
            except bank_upload.UploadError as exc:
                require(
                    target > LIMIT and not client.called and "200 MB" in str(exc),
                    "Unexpected rejection from the adapter.",
                )
                return {"decision": "rejected", "bytes": target}
            else:
                raise BenchmarkError("Expected an offline preflight only.")
        body = bank_upload.MultipartPair(portfolio, "PERCENT_POINTS", loans, payments)
        count = maximum = 0
        for chunk in body:
            maximum = max(maximum, len(chunk))
            count += len(chunk)
        require(
            count == len(body) and count > loans.size + payments.size,
            "Incomplete multipart stream.",
        )
        require(maximum <= 64 * 1024, "Unexpectedly large upload chunk.")
        return {
            "decision": "accepted",
            "bytes": target,
            "multipart_bytes": count,
            "max_chunk": maximum,
        }


def process(folder, target, batch_size, processor):
    counts = {}
    warnings = 0
    for name, kind in ((LOANS, "LOAN"), (PAYMENTS, "PAYMENT")):
        started = perf_counter()
        total = 0
        batches = 0
        source = enumerate(checked_rows(folder, name, target), 1)
        for batch in batched(source, batch_size):
            if processor is not None:
                inputs = [
                    {
                        "row_number": i,
                        "loan_type": "RETAIL",
                        "kind": kind,
                        "bare_rate_unit": "PERCENT_POINTS",
                        "data": raw,
                    }
                    for i, raw in batch
                ]
                results = list(processor.process_batch(inputs))
                require(len(results) == len(batch), f"{kind} output count mismatch.")
                for (i, raw), result in zip(batch, results, strict=True):
                    clean = result.get("data") or {}
                    require(
                        result.get("status") == "VALID"
                        and not result.get("errors")
                        and result.get("row_number") == i
                        and clean.get("loan_account_number") == raw["loan_account_number"],
                        f"{kind} validation or identifier mismatch at row {i}.",
                    )
                    if kind == "PAYMENT":
                        require(
                            clean.get("installment_number") == int(raw["installment_number"]),
                            f"Payment key mismatch at row {i}.",
                        )
                    warnings += len(result.get("warnings", []))
            total += len(batch)
            batches += 1
            if total % 250000 < len(batch):
                note(f"  {kind} | {total:,} rows")
        counts[kind] = {
            "rows": total,
            "batches": batches,
            "seconds": round(perf_counter() - started, 3),
        }
    return counts, warnings


def measure(target, batch_size, rust):
    folder = HOME / f"retail_{target}"
    processor = None
    if rust:
        from adapter.normalizers.rust_processor import RustProcessor

        processor = RustProcessor()
        require(
            processor.executable.is_file() and os.access(processor.executable, os.X_OK),
            "Rust release executable missing. Build rust_processor in release mode.",
        )
    start = perf_counter()
    if not folder.exists():
        require(shutil.disk_usage(HOME).free > target * 1.2, "Not enough space for the CSV pair.")
    manifest, created = ensure_pair(folder, target)
    setup = perf_counter() - start
    note(
        f"{target:,} bytes | {'generated' if created else 'verified previous files'} | "
        f"{manifest['loans']:,} loans | {manifest['payments']:,} installments"
    )
    start = perf_counter()
    gate = check_size_gate(folder, target)
    gate["seconds"] = round(perf_counter() - start, 3)
    start = perf_counter()
    counts, warnings = process(folder, target, batch_size, processor)
    seconds = perf_counter() - start
    require(
        counts["LOAN"]["rows"] == manifest["loans"]
        and counts["PAYMENT"]["rows"] == manifest["payments"],
        "Unexpected totals.",
    )
    result = {
        "target_payment_bytes": target,
        "mode": "csv_and_rust" if rust else "csv_only",
        "batch_size": batch_size,
        "pair": manifest,
        "generation_or_reuse_seconds": round(setup, 3),
        "created": created,
        "adapter_preflight": gate,
        "validation": counts,
        "validation_seconds": round(seconds, 3),
        "rows_per_second": round((manifest["loans"] + manifest["payments"]) / seconds, 1),
        "warnings": warnings if rust else None,
        "python_peak_mib": peak_mib(resource.RUSAGE_SELF),
        "child_peak_mib": peak_mib(resource.RUSAGE_CHILDREN) if rust else None,
    }
    return result


def run(args):
    require(sys.platform in ("darwin", "linux"), "Run this benchmark on macOS or Linux.")
    require(
        DATA.is_dir() and not DATA.is_symlink() and not HOME.is_symlink(),
        "Use a regular local_data directory.",
    )
    ignored = subprocess.run(
        [
            "git",
            "check-ignore",
            "-q",
            "local_data/benchmarks/retail_200000000/retail_payment_plan.csv",
        ],
        cwd=ROOT,
        check=False,
    )
    require(ignored.returncode == 0, "Check that local_data/ is excluded from Git.")
    HOME.mkdir(mode=0o700, exist_ok=True)
    needed = sum(size for size in SIZES if not (HOME / f"retail_{size}").exists())
    require(
        shutil.disk_usage(HOME).free > (needed + LIMIT) * 1.2,
        "Not enough space for both datasets and the temporary oversized pair.",
    )
    report = {
        "platform": platform.system(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "scope": "offline only, no HTTP or database",
        "runs": [],
    }
    for target in SIZES:
        cmd = [
            sys.executable,
            "-m",
            "scripts.benchmark_csv",
            "--run" if args.run else "--prepare",
            "--size-worker",
            str(target),
            "--batch-size",
            str(args.batch_size),
        ]
        worker = subprocess.run(cmd, cwd=ROOT, stdout=subprocess.PIPE, text=True, check=False)
        require(worker.returncode == 0, "Benchmark stopped. See the message above.")
        item = json.loads(worker.stdout)
        report["runs"].append(item)
        note(
            f"PASS | {item['mode']} | {item['validation_seconds']} s | "
            f"{item['rows_per_second']} rows/s | Python peak {item['python_peak_mib']} MiB"
        )
        if args.run:
            child = item["child_peak_mib"]
            metric = f"{child} MiB" if child is not None else "unavailable"
            note(f"  Rust child process peak {metric} | warnings {item['warnings']}")
    # One real extra byte, applied to a numeric field without changing its value.
    require(
        shutil.disk_usage(HOME).free > LIMIT * 1.2,
        "Not enough free space for the temporary limit test.",
    )
    with tempfile.TemporaryDirectory(dir=HOME, prefix=".over-") as tmp:
        folder = Path(tmp) / "pair"
        write_pair(folder, LIMIT + 1)
        report["over_limit"] = check_size_gate(folder, LIMIT + 1)
    note("PASS | adapter size check | 200000000 accepted | 200000001 rejected")
    with tempfile.NamedTemporaryFile(
        mode="w", prefix="result-", suffix=".json", dir=HOME, encoding="utf-8", delete=False
    ) as saved:
        json.dump(report, saved, indent=2)
        saved.write("\n")
    note("Report: " + str(Path(saved.name).relative_to(ROOT)))
    note("OFFLINE PASS | No bank upload or database change.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--run", action="store_true", help="Check both sizes including Rust.")
    mode.add_argument(
        "--prepare", action="store_true", help="Check the files without running Rust."
    )
    parser.add_argument("--batch-size", type=int, default=500)
    parser.add_argument("--size-worker", type=int, choices=SIZES, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not 1 <= args.batch_size <= 1000:
        parser.error("Batch size must be between 1 and 1000.")
    try:
        if args.size_worker:
            print(json.dumps(measure(args.size_worker, args.batch_size, args.run)))
        else:
            run(args)
    except (OSError, RuntimeError, ValueError) as exc:
        raise SystemExit(f"STOP | {exc}") from None


if __name__ == "__main__":
    main()
