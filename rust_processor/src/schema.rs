use crate::protocol::LoanType;

pub const COMMON_LOAN_FIELDS: &[&str] = &[
    "loan_account_number",
    "customer_type",
    "customer_id",
    "loan_status_code",
    "days_past_due",
    "final_maturity_date",
    "total_installment_count",
    "outstanding_installment_count",
    "paid_installment_count",
    "first_payment_date",
    "original_loan_amount",
    "outstanding_principal_balance",
    "nominal_interest_rate",
    "total_interest_amount",
    "kkdf_rate",
    "kkdf_amount",
    "bsmv_rate",
    "bsmv_amount",
    "grace_period_months",
    "installment_frequency",
    "loan_start_date",
    "loan_closing_date",
    "internal_rating",
    "external_rating",
];

pub const RETAIL_FIELDS: &[&str] = &[
    "insurance_included",
    "customer_district_code",
    "customer_province_code",
];

pub const COMMERCIAL_FIELDS: &[&str] = &[
    "loan_product_type",
    "loan_status_flag",
    "customer_region_code",
    "sector_code",
    "internal_credit_rating",
    "default_probability",
    "risk_class",
    "customer_segment",
];

pub const PAYMENT_FIELDS: &[&str] = &[
    "loan_account_number",
    "installment_number",
    "actual_payment_date",
    "scheduled_payment_date",
    "installment_amount",
    "principal_component",
    "interest_component",
    "kkdf_component",
    "bsmv_component",
    "installment_status",
    "remaining_principal",
    "remaining_interest",
    "remaining_kkdf",
    "remaining_bsmv",
];

pub fn loan_fields(loan_type: LoanType) -> impl Iterator<Item = &'static str> {
    let specific = match loan_type {
        LoanType::Retail => RETAIL_FIELDS,
        LoanType::Commercial => COMMERCIAL_FIELDS,
    };

    COMMON_LOAN_FIELDS.iter().chain(specific.iter()).copied()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashSet;

    #[test]
    fn test_retail_fields() {
        let fields: HashSet<_> = loan_fields(LoanType::Retail).collect();

        assert_eq!(fields.len(), 27);
        assert!(fields.contains("insurance_included"));
        assert!(!fields.contains("default_probability"));
    }

    #[test]
    fn test_commercial_fields() {
        let fields: HashSet<_> = loan_fields(LoanType::Commercial).collect();

        assert_eq!(fields.len(), 32);
        assert!(fields.contains("default_probability"));
        assert!(!fields.contains("insurance_included"));
    }

    #[test]
    fn test_payment_fields() {
        let fields: HashSet<_> = PAYMENT_FIELDS.iter().copied().collect();

        assert_eq!(fields.len(), 14);
        assert!(fields.contains("installment_number"));
        assert!(fields.contains("loan_account_number"));
    }

    #[test]
    fn test_no_duplicate_fields() {
        for loan_type in [LoanType::Retail, LoanType::Commercial] {
            let fields: Vec<_> = loan_fields(loan_type).collect();

            let unique: HashSet<_> = fields.iter().copied().collect();

            assert_eq!(fields.len(), unique.len());
        }

        let unique: HashSet<_> = PAYMENT_FIELDS.iter().copied().collect();

        assert_eq!(PAYMENT_FIELDS.len(), unique.len());
    }
}
