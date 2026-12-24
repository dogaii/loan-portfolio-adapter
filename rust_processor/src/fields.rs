use serde_json::{Value, json};

use crate::amounts::normalize_amount;
use crate::categories::{StatusField, normalize_insurance, normalize_status};
use crate::dates::normalize_date;
use crate::identifiers::normalize_identifier;
use crate::integers::normalize_integer;
use crate::rates::{BareRateUnit, normalize_probability, normalize_rate};

pub fn normalize_field(
    field: &str,
    value: &str,
    rate_unit: BareRateUnit,
) -> Result<Value, &'static str> {
    match field {
        // Identifiers
        "loan_account_number" | "customer_id" => Ok(json!(normalize_identifier(value)?)),

        // Required dates
        "loan_start_date"
        | "first_payment_date"
        | "final_maturity_date"
        | "scheduled_payment_date" => Ok(json!(normalize_date(value, true)?)),

        // Optional dates
        "loan_closing_date" | "actual_payment_date" => Ok(json!(normalize_date(value, false)?)),

        // Monetary amounts
        "original_loan_amount"
        | "outstanding_principal_balance"
        | "total_interest_amount"
        | "kkdf_amount"
        | "bsmv_amount"
        | "installment_amount"
        | "principal_component"
        | "interest_component"
        | "kkdf_component"
        | "bsmv_component"
        | "remaining_principal"
        | "remaining_interest"
        | "remaining_kkdf"
        | "remaining_bsmv" => Ok(json!(normalize_amount(value)?.to_string())),

        // Interest and tax rates
        "nominal_interest_rate" | "kkdf_rate" | "bsmv_rate" => {
            Ok(json!(normalize_rate(value, rate_unit)?.to_string()))
        }

        // Probability
        "default_probability" => Ok(json!(normalize_probability(value)?.to_string())),

        // Required non-negative integers
        "days_past_due"
        | "total_installment_count"
        | "outstanding_installment_count"
        | "paid_installment_count"
        | "grace_period_months"
        | "internal_credit_rating" => Ok(json!(normalize_integer(value, 0, true)?)),

        // Positive installment number
        "installment_number" => Ok(json!(normalize_integer(value, 1, true)?)),

        // Optional ratings
        "internal_rating" | "external_rating" => Ok(json!(normalize_integer(value, 0, false)?)),

        // Loan status
        "loan_status_code" => Ok(json!(normalize_status(value, StatusField::Loan)?)),

        // Payment status
        "installment_status" => Ok(json!(normalize_status(value, StatusField::Installment)?)),

        // Boolean
        "insurance_included" => Ok(json!(normalize_insurance(value)?)),

        // Other categorical codes
        "customer_type"
        | "loan_product_type"
        | "loan_status_flag"
        | "installment_frequency"
        | "customer_region_code"
        | "sector_code"
        | "risk_class"
        | "customer_segment"
        | "customer_district_code"
        | "customer_province_code" => Ok(json!(normalize_identifier(value)?)),

        // Unknown field
        _ => Err("UNSUPPORTED_FIELD"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::protocol::LoanType;
    use crate::schema::{PAYMENT_FIELDS, loan_fields};

    const UNIT: BareRateUnit = BareRateUnit::PercentPoints;

    #[test]
    fn test_date_dispatch() {
        assert_eq!(
            normalize_field("loan_start_date", "20250618", UNIT),
            Ok(json!("2025-06-18"))
        );
    }

    #[test]
    fn test_rate_dispatch() {
        assert_eq!(
            normalize_field("nominal_interest_rate", "5.13", UNIT),
            Ok(json!("0.0513"))
        );
    }

    #[test]
    fn test_probability_dispatch() {
        assert_eq!(
            normalize_field("default_probability", "0.0217", UNIT),
            Ok(json!("0.0217"))
        );
    }

    #[test]
    fn test_boolean_dispatch() {
        assert_eq!(
            normalize_field("insurance_included", "E", UNIT),
            Ok(json!(true))
        );
    }

    #[test]
    fn test_optional_rating_dispatch() {
        assert_eq!(
            normalize_field("external_rating", "", UNIT),
            Ok(Value::Null)
        );
    }

    #[test]
    fn test_negative_amount_dispatch() {
        assert_eq!(
            normalize_field("installment_amount", "-100", UNIT),
            Err("NEGATIVE_AMOUNT")
        );
    }

    #[test]
    fn test_payment_status_dispatch() {
        assert_eq!(
            normalize_field("installment_status", "K", UNIT),
            Ok(json!("PAID"))
        );
    }

    #[test]
    fn test_unsupported_field() {
        assert_eq!(
            normalize_field("unknown_field", "123", UNIT),
            Err("UNSUPPORTED_FIELD")
        );
    }

    #[test]
    fn test_all_schema_fields_supported() {
        for field in loan_fields(LoanType::Retail)
            .chain(loan_fields(LoanType::Commercial))
            .chain(PAYMENT_FIELDS.iter().copied())
        {
            assert_ne!(
                normalize_field(field, "0", UNIT),
                Err("UNSUPPORTED_FIELD"),
                "Missing field handler: {}",
                field
            );
        }
    }
}
