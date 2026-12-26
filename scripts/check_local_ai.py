"""Opt-in local demo. Synthetic data, no bank requests or warehouse connection."""

import argparse
import tempfile
from contextlib import closing
from pathlib import Path

from adapter.normalizers.ai_status import FIELDS, StatusSession, review_batch
from adapter.normalizers.ollama_status import MODEL, LocalOllama
from adapter.normalizers.rust_processor import RustProcessor
from scripts.large_csv import LOANS, PAYMENTS, checked_rows, write_pair

# These expectations evaluate a demo. They are never sent to the model.
CASES = {
    "LOAN": (
        ("A", "ACTIVE", "rust"),
        ("closed", "CLOSED", "rust"),
        ("Kapandı", "CLOSED", "mapped"),
        ("Kapatıldı", "CLOSED", "mapped"),
        ("Kapandı", "CLOSED", "cache"),
        ("KPL", "UNKNOWN_CATEGORY", "blocked"),
        ("ZZZX", "UNKNOWN_CATEGORY", "blocked"),
        ("", "REQUIRED", "rust"),
    ),
    "PAYMENT": (
        ("Kapalı", "PAID", "rust"),
        ("Ödendi", "PAID", "mapped"),
        ("Settled", "PAID", "mapped"),
        ("Ödendi", "PAID", "cache"),
        ("closed", "UNKNOWN_CATEGORY", "uncertain"),
        ("KPL", "UNKNOWN_CATEGORY", "blocked"),
        ("", "REQUIRED", "rust"),
    ),
}


def demo(processor, classify):
    sent = []

    def traced(field, label):
        sent.append((field, label))
        return classify(field, label)

    session = StatusSession(traced)
    failures = 0
    print(f"LOCAL | {MODEL} | synthetic RETAIL | no database", flush=True)
    with tempfile.TemporaryDirectory(prefix="teamsec-ai-") as tmp:
        folder = Path(tmp) / "data"
        write_pair(folder, 200_000)
        for kind, name in (("LOAN", LOANS), ("PAYMENT", PAYMENTS)):
            field = FIELDS[kind]
            examples = CASES[kind]
            with closing(checked_rows(folder, name, 200_000)) as rows:
                sample = next(rows)
            inputs = [
                {
                    "kind": kind,
                    "loan_type": "RETAIL",
                    "bare_rate_unit": "PERCENT_POINTS",
                    "row_number": i,
                    "data": {**sample, field: label},
                }
                for i, (label, _, _) in enumerate(examples, 1)
            ]
            print(f"{kind} | checking local model...", flush=True)
            first = list(processor.process_batch(inputs))
            output, decisions = review_batch(processor, inputs, first, session)
            for index, ((label, expected, route), row) in enumerate(
                zip(examples, output, strict=True)
            ):
                decision = decisions.get(index)
                source = (
                    "rust"
                    if decision is None
                    else ("cache" if decision.cached else decision.outcome)
                )
                if row["status"] == "VALID":
                    actual = row["data"][field]
                else:
                    actual = (row.get("errors") or [{}])[0].get("code", "INVALID")
                match = actual == expected and source == route
                failures += not match
                print(
                    f"  {label or '(empty)':<12} {actual:<19} {source:<12} {'OK' if match else 'REVIEW'}"
                )
    expected_calls = [
        (FIELDS[kind], label)
        for kind, examples in CASES.items()
        for label, _, route in examples
        if route == "mapped"
    ]
    print(
        f"Local requests {len(sent)} | expected {len(expected_calls)} | rows {sum(map(len, CASES.values()))}"
    )
    return failures == 0 and sent == expected_calls


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", required=True)
    parser.add_argument("--port", type=int, default=11434, help="Local Ollama port only")
    args = parser.parse_args()
    if not demo(RustProcessor(), LocalOllama(args.port, read_timeout=120)):
        raise SystemExit("AI REVIEW | Check the flagged rows. No mapping was published.")
    print("AI DEMO PASS | Rust recheck + fallback + cache | synthetic data only")


if __name__ == "__main__":
    main()
