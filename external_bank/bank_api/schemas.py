COMMON_LOAN_FIELDS = {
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
}


RETAIL_LOAN_FIELDS = COMMON_LOAN_FIELDS | {
    "insurance_included",
    "customer_district_code",
    "customer_province_code",
}


COMMERCIAL_LOAN_FIELDS = COMMON_LOAN_FIELDS | {
    "loan_product_type",
    "loan_status_flag",
    "customer_region_code",
    "sector_code",
    "internal_credit_rating",
    "default_probability",
    "risk_class",
    "customer_segment",
}


PAYMENT_FIELDS = {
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
}


EXPECTED_HEADERS = {
    ("RETAIL", "LOAN"): RETAIL_LOAN_FIELDS,
    ("COMMERCIAL", "LOAN"): COMMERCIAL_LOAN_FIELDS,
    ("RETAIL", "PAYMENT"): PAYMENT_FIELDS,
    ("COMMERCIAL", "PAYMENT"): PAYMENT_FIELDS,
}