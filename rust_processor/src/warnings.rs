use rust_decimal::Decimal;
use std::collections::HashMap;

use serde_json::Value;

use crate::protocol::ValidationIssue;
fn get_decimal(data: &HashMap<String, Value>, field: &str) -> Option<Decimal> {
    data.get(field)?
        .as_str()
        .and_then(|value| Decimal::from_str_exact(value).ok())
}

pub fn loan_warnings(data: &HashMap<String, Value>) -> Vec<ValidationIssue> {
    let mut warnings = Vec::new();

    let total = data.get("total_installment_count").and_then(Value::as_i64);

    let paid = data.get("paid_installment_count").and_then(Value::as_i64);

    let outstanding = data
        .get("outstanding_installment_count")
        .and_then(Value::as_i64);

    if total == Some(0) {
        warnings.push(ValidationIssue {
            field: "total_installment_count".into(),
            code: "ZERO_INSTALLMENT_COUNT".into(),
        });
    }

    if let (Some(total), Some(paid), Some(outstanding)) = (total, paid, outstanding)
        && total != paid + outstanding
    {
        warnings.push(ValidationIssue {
            field: "total_installment_count".into(),
            code: "INSTALLMENT_COUNT_MISMATCH".into(),
        });
    }

    let original = get_decimal(data, "original_loan_amount");

    let remaining = get_decimal(data, "outstanding_principal_balance");

    if let (Some(original), Some(remaining)) = (original, remaining)
        && remaining > original
    {
        warnings.push(ValidationIssue {
            field: "outstanding_principal_balance".into(),
            code: "PRINCIPAL_EXCEEDS_ORIGINAL".into(),
        });
    }

    let start = data.get("loan_start_date").and_then(Value::as_str);

    let maturity = data.get("final_maturity_date").and_then(Value::as_str);

    let first_payment = data.get("first_payment_date").and_then(Value::as_str);

    if let (Some(start), Some(maturity)) = (start, maturity)
        && start > maturity
    {
        warnings.push(ValidationIssue {
            field: "loan_start_date".into(),
            code: "START_AFTER_MATURITY".into(),
        });
    }

    if let (Some(first), Some(maturity)) = (first_payment, maturity)
        && first > maturity
    {
        warnings.push(ValidationIssue {
            field: "first_payment_date".into(),
            code: "FIRST_PAYMENT_AFTER_MATURITY".into(),
        });
    }
    warnings
}
pub fn payment_warnings(data: &HashMap<String, Value>) -> Vec<ValidationIssue> {
    let mut warnings = Vec::new();

    let status = data.get("installment_status").and_then(Value::as_str);

    let actual_date = data.get("actual_payment_date");

    match (status, actual_date) {
        (Some("PAID"), Some(Value::Null)) => {
            warnings.push(ValidationIssue {
                field: "actual_payment_date".into(),
                code: "PAID_WITHOUT_PAYMENT_DATE".into(),
            });
        }

        (Some("OPEN"), Some(Value::String(_))) => {
            warnings.push(ValidationIssue {
                field: "actual_payment_date".into(),
                code: "OPEN_WITH_PAYMENT_DATE".into(),
            });
        }

        _ => {}
    }
    let Some(amount) = get_decimal(data, "installment_amount") else {
        return warnings;
    };

    let components = [
        "principal_component",
        "interest_component",
        "kkdf_component",
        "bsmv_component",
    ];

    let mut total = Decimal::ZERO;

    for field in components {
        let Some(value) = get_decimal(data, field) else {
            return warnings;
        };

        let Some(sum) = total.checked_add(value) else {
            warnings.push(ValidationIssue {
                field: "installment_amount".into(),
                code: "COMPONENT_SUM_OVERFLOW".into(),
            });

            return warnings;
        };

        total = sum;
    }

    let tolerance = Decimal::new(1, 2);

    if (amount - total).abs() > tolerance {
        warnings.push(ValidationIssue {
            field: "installment_amount".into(),
            code: "PAYMENT_COMPONENT_MISMATCH".into(),
        });
    }

    warnings
}
#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn sample_counts(total: i32, paid: i32, outstanding: i32) -> HashMap<String, Value> {
        HashMap::from([
            ("total_installment_count".into(), json!(total)),
            ("paid_installment_count".into(), json!(paid)),
            ("outstanding_installment_count".into(), json!(outstanding)),
        ])
    }

    #[test]
    fn test_consistent_counts() {
        let data = sample_counts(12, 5, 7);

        assert!(loan_warnings(&data).is_empty());
    }

    #[test]
    fn test_inconsistent_counts() {
        let data = sample_counts(12, 5, 4);
        let warnings = loan_warnings(&data);

        assert_eq!(warnings.len(), 1);

        assert_eq!(warnings[0].code, "INSTALLMENT_COUNT_MISMATCH");
    }

    #[test]
    fn test_zero_installments() {
        let data = sample_counts(0, 0, 0);
        let warnings = loan_warnings(&data);

        assert_eq!(warnings.len(), 1);

        assert_eq!(warnings[0].code, "ZERO_INSTALLMENT_COUNT");
    }

    #[test]
    fn test_multiple_warnings() {
        let data = sample_counts(0, 2, 3);
        let warnings = loan_warnings(&data);

        assert_eq!(warnings.len(), 2);
    }

    #[test]
    fn test_missing_counts_no_false_warning() {
        let data = HashMap::new();

        assert!(loan_warnings(&data).is_empty());
    }

    fn sample_payment_amounts(amount: &str) -> HashMap<String, Value> {
        HashMap::from([
            ("installment_amount".into(), json!(amount)),
            ("principal_component".into(), json!("80")),
            ("interest_component".into(), json!("15")),
            ("kkdf_component".into(), json!("2")),
            ("bsmv_component".into(), json!("3")),
        ])
    }

    #[test]
    fn test_valid_principal_balance() {
        let data = HashMap::from([
            ("original_loan_amount".into(), json!("1000")),
            ("outstanding_principal_balance".into(), json!("750")),
        ]);

        assert!(loan_warnings(&data).is_empty());
    }

    #[test]
    fn test_excessive_principal_balance() {
        let data = HashMap::from([
            ("original_loan_amount".into(), json!("1000")),
            ("outstanding_principal_balance".into(), json!("1200")),
        ]);

        let warnings = loan_warnings(&data);

        assert_eq!(warnings[0].code, "PRINCIPAL_EXCEEDS_ORIGINAL");
    }

    #[test]
    fn test_matching_payment_components() {
        let data = sample_payment_amounts("100");

        assert!(payment_warnings(&data).is_empty());
    }

    #[test]
    fn test_payment_tolerance() {
        let data = sample_payment_amounts("100.01");

        assert!(payment_warnings(&data).is_empty());
    }

    #[test]
    fn test_payment_component_mismatch() {
        for amount in ["100.02", "99.98"] {
            let data = sample_payment_amounts(amount);
            let warnings = payment_warnings(&data);

            assert_eq!(warnings[0].code, "PAYMENT_COMPONENT_MISMATCH");
        }
    }

    #[test]
    fn test_missing_payment_component() {
        let mut data = sample_payment_amounts("100");

        data.remove("interest_component");

        assert!(payment_warnings(&data).is_empty());
    }

    #[test]
    fn test_start_after_maturity() {
        let data = HashMap::from([
            ("loan_start_date".into(), json!("2026-01-01")),
            ("final_maturity_date".into(), json!("2025-01-01")),
        ]);

        let warnings = loan_warnings(&data);

        assert_eq!(warnings[0].code, "START_AFTER_MATURITY");
    }

    #[test]
    fn test_first_payment_after_maturity() {
        let data = HashMap::from([
            ("first_payment_date".into(), json!("2026-01-01")),
            ("final_maturity_date".into(), json!("2025-01-01")),
        ]);

        let warnings = loan_warnings(&data);

        assert_eq!(warnings[0].code, "FIRST_PAYMENT_AFTER_MATURITY");
    }

    #[test]
    fn test_paid_without_date() {
        let data = HashMap::from([
            ("installment_status".into(), json!("PAID")),
            ("actual_payment_date".into(), json!(null)),
        ]);

        let warnings = payment_warnings(&data);

        assert_eq!(warnings[0].code, "PAID_WITHOUT_PAYMENT_DATE");
    }

    #[test]
    fn test_open_with_date() {
        let data = HashMap::from([
            ("installment_status".into(), json!("OPEN")),
            ("actual_payment_date".into(), json!("2025-01-01")),
        ]);

        let warnings = payment_warnings(&data);

        assert_eq!(warnings[0].code, "OPEN_WITH_PAYMENT_DATE");
    }

    #[test]
    fn test_valid_paid_installment() {
        let data = HashMap::from([
            ("installment_status".into(), json!("PAID")),
            ("actual_payment_date".into(), json!("2025-01-01")),
        ]);

        assert!(payment_warnings(&data).is_empty());
    }

    #[test]
    fn test_valid_open_installment() {
        let data = HashMap::from([
            ("installment_status".into(), json!("OPEN")),
            ("actual_payment_date".into(), json!(null)),
        ]);

        assert!(payment_warnings(&data).is_empty());
    }
}
