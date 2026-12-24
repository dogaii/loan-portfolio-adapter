use serde::{Deserialize, Serialize};
use serde_json::Value;

use std::collections::HashMap;
use std::num::NonZeroU64;

use crate::rates::BareRateUnit;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "UPPERCASE")]
pub enum LoanType {
    Retail,
    Commercial,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "UPPERCASE")]
pub enum RecordKind {
    Loan,
    Payment,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct InputRecord {
    pub loan_type: LoanType,
    pub kind: RecordKind,
    pub row_number: NonZeroU64,
    pub bare_rate_unit: BareRateUnit,
    pub data: HashMap<String, String>,
}
#[derive(Debug, Serialize)]
pub struct ValidationIssue {
    pub field: String,
    pub code: String,
}

#[derive(Debug, Serialize)]
#[serde(tag = "status", rename_all = "UPPERCASE")]
pub enum OutputRecord {
    Valid {
        row_number: NonZeroU64,
        data: HashMap<String, Value>,
        warnings: Vec<ValidationIssue>,
    },

    Invalid {
        row_number: NonZeroU64,
        errors: Vec<ValidationIssue>,
        warnings: Vec<ValidationIssue>,
    },
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn sample_input() -> Value {
        json!({
            "loan_type": "COMMERCIAL",
            "kind": "LOAN",
            "row_number": 1,
            "bare_rate_unit": "PERCENT_POINTS",
            "data": {
                "loan_account_number": "TEST_001",
                "nominal_interest_rate": "5.13"
            }
        })
    }

    #[test]
    fn test_valid_input() {
        let record: InputRecord = serde_json::from_value(sample_input()).unwrap();

        assert_eq!(record.loan_type, LoanType::Commercial);
        assert_eq!(record.kind, RecordKind::Loan);
        assert_eq!(record.row_number.get(), 1);
        assert_eq!(record.bare_rate_unit, BareRateUnit::PercentPoints);
    }

    #[test]
    fn test_invalid_loan_type() {
        let mut input = sample_input();
        input["loan_type"] = json!("UNKNOWN");

        assert!(serde_json::from_value::<InputRecord>(input).is_err());
    }

    #[test]
    fn test_invalid_row_number() {
        let mut input = sample_input();
        input["row_number"] = json!(0);

        assert!(serde_json::from_value::<InputRecord>(input).is_err());
    }

    #[test]
    fn test_invalid_record_kind() {
        let mut input = sample_input();
        input["kind"] = json!("OTHER");

        assert!(serde_json::from_value::<InputRecord>(input).is_err());
    }

    #[test]
    fn test_unknown_input_field() {
        let mut input = sample_input();
        input["unexpected"] = json!("value");

        assert!(serde_json::from_value::<InputRecord>(input).is_err());
    }

    #[test]
    fn test_valid_output() {
        let mut data = HashMap::new();

        data.insert("amount".to_string(), json!("150.25"));
        data.insert("insured".to_string(), json!(true));

        let output = OutputRecord::Valid {
            row_number: NonZeroU64::new(1).unwrap(),
            data,
            warnings: vec![],
        };

        let result = serde_json::to_value(output).unwrap();

        assert_eq!(result["status"], "VALID");
        assert_eq!(result["data"]["amount"], "150.25");
        assert_eq!(result["data"]["insured"], true);
    }

    #[test]
    fn test_invalid_output() {
        let output = OutputRecord::Invalid {
            row_number: NonZeroU64::new(2).unwrap(),
            errors: vec![ValidationIssue {
                field: "loan_start_date".to_string(),
                code: "INVALID_DATE".to_string(),
            }],
            warnings: vec![],
        };

        let result = serde_json::to_value(output).unwrap();

        assert_eq!(result["status"], "INVALID");
        assert_eq!(result["errors"][0]["code"], "INVALID_DATE");
    }
}
