# TeamSec | Validation and normalization rules

**Step 4.3 · Proposed implementation contract · 24 December 2026**

This document records decisions for the four masked sample files. It describes the checks to implement and test. TeamSec specifies the date, rate and category examples and requires field validation, payment-to-loan checks and preservation of the last valid portfolio. The remaining business rules below are project assumptions until the bank confirms them.

## 1. What happens to a record?

1. The bank service checks the two CSV headers, encoding and column counts. It preserves raw text and assigns a record number starting at 1 after each header.
2. The adapter fetches both datasets using the same authenticated bank, loan type and published version. Keep the source values unchanged in the bank service.
3. Rust trims surrounding whitespace on values, normalizes supported formats and validates each value. Keep zeros. Preserve identifier case and leading zeros.
4. The adapter checks loans and payments together in staging. One blocking error anywhere prevents replacement of the entire portfolio. A warning allows publication with a review flag. Keep the last successful data, version and profile on failure.
5. Each issue includes the source version, record kind, record number, field, severity, code and a safe explanation. Count all issues, cap the row examples and never include complete rows or secrets.

## 2. Missing values

All columns in the applicable schema must be present. A nullable column can contain an empty value. Treat empty or whitespace-only cells as missing. A missing required value produces REQUIRED. A supplied but invalid optional value still produces an error. Preserve literal strings such as “N/A” unless the feed explicitly defines a missing marker. Never turn NaN or Infinity into a valid number. The inspection script used a broader exploratory missing-value list.

| Nullable field      | COMMERCIAL blanks |     RETAIL blanks | Handling                                  |
| ------------------- | ----------------: | ----------------: | ----------------------------------------- |
| loan_closing_date   |     4,440 / 4,440 |   25,430 / 25,430 | Null if absent                            |
| actual_payment_date |   21,553 / 25,070 | 185,195 / 269,442 | Null if absent. Compare with status below |
| internal_rating     |        40 / 4,440 |      172 / 25,430 | Null if absent                            |
| external_rating     |       182 / 4,440 |      182 / 25,430 | Null if absent                            |

The commercial internal_credit_rating is a separate field. It was present in all 4,440 rows. Other applicable fields are provisionally required. Compute missing percentages even for nullable fields. Exclude inapplicable subtype fields from that portfolio's profile.

## 3. Shared conversion rules

### Dates

Accept exactly YYYYMMDD, DD.MM.YYYY or YYYY-MM-DD after trimming. Require valid calendar dates in years 0001–9999 and emit YYYY-MM-DD. Reject a nonempty invalid value with INVALID_DATE. Never guess a locale or substitute today's date.

| Input                            | Expected result |
| -------------------------------- | --------------- |
| 20240115, 15.01.2024, 2024-01-15 | 2024-01-15      |
| 29.02.2024                       | 2024-02-29      |
| 29.02.2023, 20240230, 2024-1-5   | INVALID_DATE    |
| Empty loan_closing_date          | null            |
| Empty scheduled_payment_date     | REQUIRED        |

### Rates and probability

Use exact decimal arithmetic. Preserve the source period. Do not annualize rates. For a recognized explicit suffix, percent means divide by 100 and bps means divide by 10,000. Allow spaces before the suffix and case-insensitive bps. For a bare value in nominal_interest_rate, kkdf_rate or bsmv_rate, use the snapshot's bare_rate_unit. Require an explicit feed convention if the unit is unknown. Never infer a unit from the size of a number. One declared unit cannot disambiguate mixed bare units in the same feed.

| Raw input | Field or convention       | Normalized fraction |
| --------- | ------------------------- | ------------------: |
| 18.5%     | Explicit percent          |               0.185 |
| 1850 bps  | Explicit basis points     |               0.185 |
| 0.185     | FRACTION                  |               0.185 |
| 0.185     | PERCENT_POINTS            |             0.00185 |
| 50.67     | PERCENT_POINTS            |              0.5067 |
| 100       | PERCENT_POINTS            |                   1 |
| 0.0217    | default_probability, bare |              0.0217 |

The sample interest and tax rates are provisionally percentage points. Bare default_probability is always interpreted separately as a fraction in [0, 1]. All 4,440 probability values fall between 0.0093 and 0.7997. Explicit % or bps inputs must be converted before checking the probability range. Reject negative rates under this sample policy. Do not use observed maxima as permanent limits.

### Categories

Use field-specific mappings. Trim surrounding whitespace and match known text aliases case-insensitively, including Turkish spelling variants. The loan and installment codes remain separate because a loan can close and a payment can be paid.

| Input           | loan_status_code | installment_status |
| --------------- | ---------------- | ------------------ |
| A               | ACTIVE           | OPEN               |
| K, Kapalı, Paid | CLOSED           | PAID               |

Accept the canonical code for each field on repeat processing. The sample loans only show A. For payments, all 206,748 A rows lack an actual payment date and all 87,764 K rows have one. This supports the proposed mapping, but the bank has not confirmed its meaning. Preserve loan_status_flag as a separate source code until confirmed. Preserve customer_type (I/T/V observed) and other opaque codes without assigning labels. For insurance_included, E maps to true and H to false as a documented assumption.

Reject unknown required controlled categories with UNKNOWN_CATEGORY until a safe mapping exists. If the optional AI feature is enabled, restrict it to unresolved safe category labels and require a validated enum. Never send a full record. The core must run offline.

## 4. Column dictionary

Every field below is taken from a supplied header. The two loan types share 24 fields. The 14 payment fields are identical across loan types. Code fields are categorical even if numeric-looking. Amounts use finite exact decimals with a dot separator. Reject invalid formats, out-of-range values and precision overflow rather than silently rounding. Integer counts must be whole numbers. Treat ratings as numeric scores for this initial policy, pending confirmation of the rating scheme.

### Common loan fields (24)

| Field                           | Type          | Nullable | Rule                                                                                                    |
| ------------------------------- | ------------- | -------- | ------------------------------------------------------------------------------------------------------- |
| `customer_id`                   | Identifier    | No       | Nonempty. One customer may hold several loans.                                                          |
| `customer_type`                 | Code          | No       | Preserve as nonempty text. Do not infer meaning from the sample codes.                                  |
| `loan_account_number`           | Identifier    | No       | Nonempty. Unique for loans within the candidate portfolio. Payments must reference that same candidate. |
| `loan_status_code`              | Status        | No       | Apply the field-specific mapping in section 3.                                                          |
| `days_past_due`                 | Integer       | No       | At least 0.                                                                                             |
| `final_maturity_date`           | Date          | No       | Apply the date rules in section 3.                                                                      |
| `total_installment_count`       | Integer       | No       | At least 0. Flag zero for review.                                                                       |
| `outstanding_installment_count` | Integer       | No       | At least 0.                                                                                             |
| `paid_installment_count`        | Integer       | No       | At least 0.                                                                                             |
| `first_payment_date`            | Date          | No       | Apply the date rules in section 3.                                                                      |
| `original_loan_amount`          | Amount        | No       | At least 0. Preserve the exact amount.                                                                  |
| `outstanding_principal_balance` | Amount        | No       | At least 0. Preserve the exact amount.                                                                  |
| `nominal_interest_rate`         | Rate          | No       | At least 0. Convert with the declared unit policy.                                                      |
| `total_interest_amount`         | Amount        | No       | At least 0. Preserve the exact amount.                                                                  |
| `kkdf_rate`                     | Rate          | No       | At least 0. Convert with the declared unit policy.                                                      |
| `kkdf_amount`                   | Amount        | No       | At least 0. Preserve the exact amount.                                                                  |
| `bsmv_rate`                     | Rate          | No       | At least 0. Convert with the declared unit policy.                                                      |
| `bsmv_amount`                   | Amount        | No       | At least 0. Preserve the exact amount.                                                                  |
| `grace_period_months`           | Integer       | No       | At least 0.                                                                                             |
| `installment_frequency`         | Code          | No       | Preserve as nonempty text. Do not infer meaning from the sample codes.                                  |
| `loan_start_date`               | Date          | No       | Apply the date rules in section 3.                                                                      |
| `loan_closing_date`             | Date          | Yes      | Apply the date rules in section 3.                                                                      |
| `internal_rating`               | Integer score | Yes      | At least 0 if present. Preserve zero.                                                                   |
| `external_rating`               | Integer score | Yes      | At least 0 if present. Preserve zero.                                                                   |

### RETAIL only (3)

| Field                    | Type    | Nullable | Rule                                                                   |
| ------------------------ | ------- | -------- | ---------------------------------------------------------------------- |
| `insurance_included`     | Boolean | No       | E → true, H → false. Reject unknown values.                            |
| `customer_district_code` | Code    | No       | Preserve as nonempty text. Do not infer meaning from the sample codes. |
| `customer_province_code` | Code    | No       | Preserve as nonempty text. Do not infer meaning from the sample codes. |

### COMMERCIAL only (8)

| Field                    | Type          | Nullable | Rule                                                                   |
| ------------------------ | ------------- | -------- | ---------------------------------------------------------------------- |
| `loan_product_type`      | Code          | No       | Preserve as nonempty text. Do not infer meaning from the sample codes. |
| `loan_status_flag`       | Code          | No       | Preserve as nonempty text. Do not infer meaning from the sample codes. |
| `customer_region_code`   | Code          | No       | Preserve as nonempty text. Do not infer meaning from the sample codes. |
| `sector_code`            | Code          | No       | Preserve as nonempty text. Do not infer meaning from the sample codes. |
| `internal_credit_rating` | Integer score | No       | At least 0 if present. Preserve zero.                                  |
| `default_probability`    | Probability   | No       | Decimal fraction from 0 to 1 inclusive. Bare values remain fractions.  |
| `risk_class`             | Code          | No       | Preserve as nonempty text. Do not infer meaning from the sample codes. |
| `customer_segment`       | Code          | No       | Preserve as nonempty text. Do not infer meaning from the sample codes. |

### Payment plan for both types (14)

| Field                    | Type       | Nullable | Rule                                                                                                    |
| ------------------------ | ---------- | -------- | ------------------------------------------------------------------------------------------------------- |
| `loan_account_number`    | Identifier | No       | Nonempty. Unique for loans within the candidate portfolio. Payments must reference that same candidate. |
| `installment_number`     | Integer    | No       | At least 1. Unique per loan in the same candidate portfolio.                                            |
| `actual_payment_date`    | Date       | Yes      | Apply the date rules in section 3.                                                                      |
| `scheduled_payment_date` | Date       | No       | Apply the date rules in section 3.                                                                      |
| `installment_amount`     | Amount     | No       | At least 0. Preserve the exact amount.                                                                  |
| `principal_component`    | Amount     | No       | At least 0. Preserve the exact amount.                                                                  |
| `interest_component`     | Amount     | No       | At least 0. Preserve the exact amount.                                                                  |
| `kkdf_component`         | Amount     | No       | At least 0. Preserve the exact amount.                                                                  |
| `bsmv_component`         | Amount     | No       | At least 0. Preserve the exact amount.                                                                  |
| `installment_status`     | Status     | No       | Apply the field-specific mapping in section 3.                                                          |
| `remaining_principal`    | Amount     | No       | At least 0. Preserve the exact amount.                                                                  |
| `remaining_interest`     | Amount     | No       | At least 0. Preserve the exact amount.                                                                  |
| `remaining_kkdf`         | Amount     | No       | At least 0. Preserve the exact amount.                                                                  |
| `remaining_bsmv`         | Amount     | No       | At least 0. Preserve the exact amount.                                                                  |

## 5. Cross-record decisions

| Condition                                                                                            | Outcome                                                                                                              |
| ---------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------- |
| Duplicate loan or duplicate (loan, installment number) in one snapshot                               | Error. Never discard duplicates silently                                                                             |
| Payment refers to a loan found only in an older version, a different tenant or a different loan type | Error. Require a matching loan in the staged candidate                                                               |
| No loans, a file is missing or the retrieved count differs from the source version                   | Error. Protect the current portfolio                                                                                 |
| Loan has no payment schedule in the candidate                                                        | Warning pending a confirmed completeness rule                                                                        |
| OPEN installment has an actual date or PAID installment lacks one                                    | Warning. Preserve the date and reported status                                                                       |
| Total installments is zero                                                                           | Warning. Observed for 863 commercial loans                                                                           |
| Total count differs from paid plus outstanding                                                       | Warning. Observed for 2,468 commercial and 16,383 retail loans                                                       |
| Balance exceeds original amount                                                                      | Warning. Observed for 1,555 commercial and 1,447 retail loans                                                        |
| Absolute difference between installment amount and the four components exceeds 0.01                  | Warning. Observed for 25,042 commercial and 269,417 retail installments. Aggregate warnings to avoid flooding the UI |
| Maturity precedes loan start or first payment follows maturity                                       | Warning pending confirmed date rules                                                                                 |

The supplied files are masked. The cause of these discrepancies is unknown. Never modify amounts or dates to make them agree. The warehouse must retain the last valid version if any blocking error is present.

## 6. Verification still required

- Test each rule independently with synthetic rows. Cover invalid values, zeros, missing fields, leap years and both unit profiles.
- Test both complete masked file pairs through Rust. Reconcile source and output counts, type-specific fields, nulls, errors and warnings.
- Test an orphan payment referring to an old loan and to another tenant with the same ID.
- Prove that rejected candidates leave the warehouse, profile and current version unchanged.
- The source test helper currently fills most fields with '0'. Build separate valid financial fixtures before testing the adapter.
