# Reproducing the large-file check

## Offline benchmark

Use Python 3.12 or higher on macOS or Linux in the project environment. Run from the repository root with at least 500 MB free and keep `local_data/` ignored. This step uses the installed adapter and the release build of the Rust processor. It requires no running server, database or API key.

```sh
cargo build --release --locked --manifest-path rust_processor/Cargo.toml
python -m pytest -q tests/test_large_csv.py
python -m scripts.benchmark_csv --run
```

Use `--prepare` in place of `--run` to check file generation and ordered keys without Rust. The default batch size is 500. To try smaller batches, use `--run --batch-size 250`. No change to application settings is needed.

## Test data

The size convention is decimal MB per input file, including the header and line endings. A pair contains separate loan and payment files. The combined request includes both files and multipart framing.

| Payment file size in bytes | Loans | Installments | Expected adapter size decision |
|---:|---:|---:|---|
| 10,000,000 | 9,900 | 118,800 | Accept |
| 200,000,000 | 198,019 | 2,376,228 | Accept |
| 200,000,001 | 198,019 | 2,376,228 | Reject before contacting the bank |

The generator creates synthetic RETAIL records without reading the supplied datasets. Each loan has twelve monthly installments, three paid and nine outstanding. Interest and taxes are zero. The principal per installment varies between 1,000 and 1,099. Balances are exact, with no currency assumption. The rate convention is PERCENT_POINTS.

The files use UTF-8-compatible ASCII, a semicolon delimiter and CRLF. Whole loan groups are kept together. Writing selected zero amounts with one additional decimal place produces the exact byte length while preserving the numeric values. The two largest payment files differ by one byte.

The exact-limit loan file is 27,525,147 bytes. Both pairs and their manifests remain under `local_data/benchmarks/retail_<payment bytes>/`. The temporary oversized pair is removed after testing. Existing pairs are reused only if the file sizes and SHA-256 hashes match the saved manifest. A changed pair stops the run. Move that folder aside if you want to preserve it and generate a new one.

## Reading a result

Each successful run writes a new local `result-*.json` containing counts, sizes, times, batch size and memory measurements. Each dataset runs in its own worker. Compare results from the same machine with the same batch size and mode.

- Validation time covers both CSV files, key checks and, in full mode, Python-to-Rust processing. Generation, manifest verification and the multipart stream have separate timings.
- The worker reads a batch at a time. The expected loan ID and installment number follow from position. That property applies to this ordered synthetic data. The warehouse still uses scoped database joins for real inputs.
- The adapter size check uses the real upload validation and stops at the bank client constructor. Accepted pairs also pass through the multipart iterator, where the emitted byte count and maximum chunk size are checked.
- Peak resident memory is recorded in MiB per worker with getrusage. The Python peak includes preparation and validation. The child peak is the OS-reported high-water mark for completed children, which in this worker are Rust invocations. A zero OS result is recorded as unavailable. Do not add the peaks together. They may occur at different times.
- This is one workload with regular data and warm file caches. It cannot establish a worst case for other row widths or distributions.

## Separate integration evidence

This offline run stops before the bank connection. It does not establish that the bank endpoint, network, database writes or full synchronization can handle the limit. The separate [integration benchmark](BENCHMARK_RESULTS.md) measured those stages, checked active counts and profiles, exercised an oversized request and confirmed that a rejected candidate left existing data unchanged. Keep these test files out of live demo portfolios.
