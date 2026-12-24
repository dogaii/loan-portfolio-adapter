use crate::warnings::{loan_warnings, payment_warnings};
use std::collections::HashMap;

use crate::fields::normalize_field;
use crate::protocol::{InputRecord, OutputRecord, RecordKind, ValidationIssue};
use crate::schema::{PAYMENT_FIELDS, loan_fields};

pub fn process_record(record: InputRecord) -> OutputRecord {
    let expected: Vec<&str> = match record.kind {
        RecordKind::Loan => loan_fields(record.loan_type).collect(),
        RecordKind::Payment => PAYMENT_FIELDS.to_vec(),
    };

    let mut normalized = HashMap::with_capacity(expected.len());
    let mut errors = Vec::new();

    // Check missing fields and normalize values
    for &field in &expected {
        let Some(value) = record.data.get(field) else {
            errors.push(ValidationIssue {
                field: field.to_string(),
                code: "MISSING_FIELD".to_string(),
            });

            continue;
        };

        match normalize_field(field, value, record.bare_rate_unit) {
            Ok(result) => {
                normalized.insert(field.to_string(), result);
            }

            Err(code) => {
                errors.push(ValidationIssue {
                    field: field.to_string(),
                    code: code.to_string(),
                });
            }
        }
    }

    // Check unexpected fields
    for field in record.data.keys() {
        if !expected.contains(&field.as_str()) {
            errors.push(ValidationIssue {
                field: field.clone(),
                code: "UNEXPECTED_FIELD".to_string(),
            });
        }
    }
    let warnings = match record.kind {
        RecordKind::Loan => loan_warnings(&normalized),
        RecordKind::Payment => payment_warnings(&normalized),
    };
    // Return the final result
    if errors.is_empty() {
        OutputRecord::Valid {
            row_number: record.row_number,
            data: normalized,
            warnings,
        }
    } else {
        OutputRecord::Invalid {
            row_number: record.row_number,
            errors,
            warnings,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    use crate::protocol::LoanType;
    use crate::rates::BareRateUnit;

    use serde_json::json;
    use std::num::NonZeroU64;

    fn sample_payment() -> InputRecord {
        let mut data: HashMap<String, String> = PAYMENT_FIELDS
            .iter()
            .map(|field| (field.to_string(), "0".to_string()))
            .collect();

        data.insert("loan_account_number".into(), "TEST_001".into());

        data.insert("installment_number".into(), "1".into());

        data.insert("scheduled_payment_date".into(), "20250115".into());

        data.insert("actual_payment_date".into(), "".into());

        data.insert("installment_status".into(), "A".into());

        data.insert("installment_amount".into(), "100".into());

        data.insert("principal_component".into(), "100".into());

        InputRecord {
            loan_type: LoanType::Retail,
            kind: RecordKind::Payment,
            row_number: NonZeroU64::new(1).unwrap(),
            bare_rate_unit: BareRateUnit::PercentPoints,
            data,
        }
    }

    #[test]
    fn test_valid_payment_record() {
        let result = process_record(sample_payment());

        match result {
            OutputRecord::Valid { data, .. } => {
                assert_eq!(data.len(), 14);

                assert_eq!(data["scheduled_payment_date"], json!("2025-01-15"));

                assert_eq!(data["installment_status"], json!("OPEN"));

                assert_eq!(data["actual_payment_date"], json!(null));
            }

            _ => panic!("Expected valid record"),
        }
    }

    #[test]
    fn test_multiple_errors_collected() {
        let mut record = sample_payment();

        record
            .data
            .insert("installment_amount".into(), "-100".into());

        record
            .data
            .insert("scheduled_payment_date".into(), "invalid".into());

        match process_record(record) {
            OutputRecord::Invalid { errors, .. } => {
                assert_eq!(errors.len(), 2);

                assert!(errors.iter().any(|e| e.code == "NEGATIVE_AMOUNT"));

                assert!(errors.iter().any(|e| e.code == "INVALID_DATE"));
            }

            _ => panic!("Expected invalid record"),
        }
    }

    #[test]
    fn test_missing_field() {
        let mut record = sample_payment();

        record.data.remove("actual_payment_date");

        match process_record(record) {
            OutputRecord::Invalid { errors, .. } => {
                assert_eq!(errors[0].code, "MISSING_FIELD");
            }

            _ => panic!("Expected missing field error"),
        }
    }

    #[test]
    fn test_unexpected_field() {
        let mut record = sample_payment();

        record.data.insert("unknown_column".into(), "123".into());

        match process_record(record) {
            OutputRecord::Invalid { errors, .. } => {
                assert_eq!(errors[0].code, "UNEXPECTED_FIELD");
            }

            _ => panic!("Expected unexpected field error"),
        }
    }
}
