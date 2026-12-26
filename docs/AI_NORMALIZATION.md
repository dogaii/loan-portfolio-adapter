# Local category normalization

The optional reviewer handles unknown loan and installment statuses inside the adapter. The feature is off unless the adapter process receives `TEAMSEC_AI_ENABLED=1`. Its local client uses `127.0.0.1` on port 11434. Set `TEAMSEC_OLLAMA_PORT` only for another loopback port. An invalid port leaves the original Rust-only path in place. No request can change these settings.

## Reproduce the demo

From the repository root, activate the Python environment. Use the release Rust executable. The unit tests replace model calls and do not need an Ollama server.

```sh
cargo build --release --locked --manifest-path rust_processor/Cargo.toml
python -m pytest -q tests/test_ai_status.py tests/test_ai_sync.py
```

For the optional live experiment, install Ollama and run a local instance. These commands use the default loopback port. Skip the server command if an appropriate local-only instance is already running.

```sh
OLLAMA_HOST=127.0.0.1:11434 OLLAMA_NO_CLOUD=1 ollama serve
```

In a second terminal, activate the environment and run the following from the repository root.

```sh
OLLAMA_HOST=127.0.0.1:11434 ollama pull qwen3:4b-instruct
python -m scripts.check_local_ai --run
```

The download needs internet access. Inference uses only the installed local model. The program expects 15 synthetic cases and four distinct model calls. It prints the route for each case and flags unexpected answers for review. A successful demo is evidence for the examples tested. It cannot establish accuracy on unseen banking terms.

## Decision rules

1. Keep Rust as the first validator. A valid row, an empty required field or a row with several errors skips the model. Only a single UNKNOWN_CATEGORY error in the correct status field is eligible.
2. Check the label against a short, reviewed vocabulary before forming a request. This list limits what may leave the adapter process. It contains no label-to-code mappings. Reject arbitrary text, identifiers, instructions and unrecognized abbreviations. A bank codebook would be needed to interpret KPL safely.
3. A closed installment record alone does not prove payment. Likewise, a single payment alone does not show that a loan has been settled. The existing deterministic aliases remain unchanged.
4. Send one JSON value to a local chat endpoint. The field selects a fixed instruction and a strict output schema. Row contents, customer IDs, loan identifiers, tenant names, dates and amounts are excluded. The client disables environment proxies, redirects and tools. Only the loopback address is supported.
5. Require an unambiguous code from the correct field. A loan may be ACTIVE or CLOSED. An installment may be OPEN or PAID. UNKNOWN, an uncertain answer, malformed JSON, unsupported fields, a timeout or a missing model leaves the row invalid. UNKNOWN is a decision outcome and is never a valid warehouse status.
6. Retry only proposed changes through Rust in a bounded batch. Keep the original failure if the second validation fails. A syntactically valid answer can still be wrong. Review the observed mappings against business examples before enabling any publication.

## Check the sync connection

With the server and model above available, run the following command. Docker Desktop and a local postgres:17 image are required. The verifier creates a private database and temporary synthetic credentials. It never opens the demo bank, reads its keys, or updates its portfolios. It replaces bank transport with synthetic pages and sends the status labels through the installed Rust executable and local model.

```sh
python -m scripts.check_ai_sync --run
```

The first check disables AI and expects four unresolved statuses. The next attempts enable AI only in the test process.

| Check | Expected result |
| --- | --- |
| BANK001 v1 | Two loans and 24 installments, two model calls, two in-memory hits |
| BANK001 v2 | Four previously published mappings, zero new calls, repeated version skipped |
| BANK001 v3 | KPL is blocked, the audit hides the input, v2 data and profile are unchanged |
| BANK002 v1 | Two independent calls, no reuse of BANK001 decisions |
| Dashboard | Two temporary sessions see 12 and four decisions respectively. Revoked keys lose access. |

The temporary warehouse is discarded. Its entries do not appear in the normal dashboard. A different model response should be investigated before real use. The check deliberately stops on an unexpected mapping.

## Integration and caching

A process can opt into review for command-line checks, manual syncs and polling. Each process reads its own environment. The default path bypasses the reviewer entirely, including stored results. Enabling the feature changes the handling of new attempts only. An already published version still skips a repeated publish.

1. Scope work to a single locked portfolio. The existing PostgreSQL advisory lock prevents concurrent syncs from classifying the same portfolio. Different banks and loan types never share decisions.
2. Run the normalizer on the current page. Approved labels are trimmed, normalized to Unicode NFC and case-folded for lookup. Rust-only rows generate no AI event.
3. At the first eligible label, read a small set of the latest reusable results for this portfolio, field, normalized label and policy. A result is eligible only if it came directly from the model, passed the recheck and belongs to a successfully published run. Checks, pending attempts and failed publications cannot seed this cache.
4. Evaluate a 24-hour window at lookup time and keep that selection for the remainder of the run. Reuse never extends its lifetime. A model or policy change requires a new POLICY value in the warehouse review module, including when model weights change under the same tag. Retained audit events remain visible after cache expiry.
5. Reuse raw model decisions in memory for this run only, including uncertain and malformed replies. A transport failure stops further fresh requests in the run. Retry failures in a later run. Make at most 16 distinct model calls per run, excluding stored hits. Recheck every proposal through Rust, including memory and database hits.
6. Write decisions in bounded batches. If an audit write fails, do not publish the new snapshot. The normal cross-file checks still apply. The model cannot bypass a duplicate, orphan payment or unrelated validation failure.

## Reading the log

Sign in with an adapter key, select Commercial or Retail and open **Sync history → AI mappings**. The read-only view lists 25 entries at a time. Signed page links are bound to the selected portfolio. A model decision may be recorded for a row even if a later error prevents publication.

| Display | Meaning |
| --- | --- |
| Local model | The adapter attempted a request for this label. |
| Same run | An earlier answer in the same sync was reused. |
| Saved mapping | The suggestion came from a successful publication. |
| Local rule | A safety rule, call limit or outage prevented a request. |
| Redacted | Unsafe or unapproved source text was discarded. |
| UNKNOWN | No change was accepted. The original validation error remains. |

The log contains the approved label or a null marker, assigned code, field, row number, outcome, origin, policy, time and run reference. It excludes raw prompts, raw responses, identifiers from the CSV and complete financial records. Events remain with the run. Cache expiry limits reuse and does not delete audit history. Database or process failure can interrupt a page before its audit is written. Such an incomplete run cannot supply a published mapping.

## Local example results

In the first Mac demo, the installed Qwen3 4B Instruct model and Rust release passed all 15 synthetic examples. Four local calls handled Kapandı and Kapatıldı for loans and Ödendi and Settled for installments. Two repeated labels reused decisions. The installment label closed remained uncertain. KPL stayed unresolved without a bank codebook. These examples cover a small regression check. Accuracy on new labels remains unknown.
