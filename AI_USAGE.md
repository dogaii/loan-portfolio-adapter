# How I used AI

I used **ChatGPT** to work through the requirements and investigate unexpected results. **Codex** helped me write and revise the Python and Rust code, dashboard, tests and documentation.

## Key prompts and discussions in brief

### 1. Can we reproduce the 11,242 warnings without using the adapter?

I first added up principal, interest, KKDF and BSMV by hand. When the sum didn’t match the installment amount, I asked ChatGPT to double-check my math. It found the same difference.

We then checked all 11,251 installments for the first 2,000 commercial loans directly in the CSVs. With a tolerance of 0.01, we found 5,626 amounts above the sum and 5,616 below it.

**5,626 + 5,616 = 11,242.** That matched the dashboard exactly. The difference was already in the CSV. I still couldn’t tell which amount was correct.

### 2. Could Python lose a payment even if Rust reported success?

I used a [small test program](tests/test_rust_processor.py) to replay two valid payments. Once the original output passed, I changed one thing at a time.

| Payments returned | Exit code | Result |
| --- | --- | --- |
| 2 of 2 | 0 | Accepted |
| 1 of 2 | 0 | Rejected despite the success code |
| 2 of 2 | 17 | Rejected despite the correct row count |

### 3. How would we catch a single changed balance after a failed update?

A row count would miss it. I submitted a payment with no matching loan and got HTTP 422 with `ORPHAN_PAYMENT`. A script compared the data before and after rejection. Checksums covering all 26,000 synthetic records matched, as did the statistics for all 41 fields.

To check what happens when validation succeeds but the database fails, a [second test](tests/test_warehouse.py) forced an error **after the new rows had been inserted**. The rollback restored the previous portfolio.

### 4. Does a closed installment mean it was paid?

The [optional status check](docs/AI_NORMALIZATION.md) runs Qwen3 4B Instruct locally through Ollama. It’s off by default. This line comes from the [installment prompt](adapter/normalizers/ollama_status.py).

> Closing a record alone does not prove payment.

Rust can check that `PAID` is a valid installment code. It can’t tell whether money changed hands. The adapter leaves `closed` unresolved for installments without asking the model to guess.

In the live demo, Qwen mapped the loan status `Kapandı` to `CLOSED`. In a [separate test](tests/test_ai_sync.py), I simulated a confident reply of `{"code":"PAID","certain":true}` for the same input. The adapter rejected the installment code, kept the previous portfolio and asked again on the next update. The bad answer didn’t carry over.

## Where the AI got it wrong

**A misleading test.** An AI-generated script said the login form was missing. I’d just signed in through Chrome, and the server log confirmed it. The script reported a missing form for every non-200 response. We reproduced the message with an invalid host (HTTP 400), corrected the test host and separated HTTP errors from missing fields. The check passed for all three banks.

**A login bug.** A separate browser test showed that the initial referrer policy blocked a valid sign-in. We changed it to `same-origin` and [checked both cases](tests/test_dashboard.py). A valid login worked. A request without a CSRF token still returned HTTP 403.

**A broken install command.** When Rust couldn’t find `chrono`, I checked the first error in the terminal. Cargo had rejected `--features std` in ChatGPT’s command. I ran `cargo add chrono` and reran the tests. All 10 passed at that stage.

## How I verified the code

- **Bank isolation.** I [tested the same account number](tests/test_warehouse_api.py) across three banks and both loan types. Each portfolio returned its own customer and payment plan.
- **Upload limit.** The [bank accepted 200,000,000 bytes](docs/BENCHMARK_RESULTS.md). One byte more triggered HTTP 413 and left its data unchanged.
- **Clean setup.** I ran the [tests](README.md#tests) on my Mac from a fresh checkout with new credentials. All 414 tests and two subtests passed.

## Where I chose to work without AI

**Financial decisions.** I asked the provider how they calculated the installments. Until that’s clear, I keep the original values and [flag differences above 0.01](docs/VALIDATION_RULES.md). I chose that tolerance and tested it in both directions. For a total of 100, 99.99 and 100.01 passed without warnings. The test flagged 99.98 and 100.02.

**Manual review.** I traced one loan from the CSV to its payment plan in the dashboard by hand. Two loans could swap schedules without changing a single portfolio total.

**Access to data.** Amounts, dates and bank access follow fixed rules. I [checked the outgoing request](tests/test_ai_status.py) to confirm that the only record value sent to the local model is an approved status label.
