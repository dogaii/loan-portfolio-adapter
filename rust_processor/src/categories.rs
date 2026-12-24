use crate::clean_value;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StatusField {
    Loan,
    Installment,
}

pub fn normalize_status(value: &str, field: StatusField) -> Result<&'static str, &'static str> {
    let value = clean_value(value).ok_or("REQUIRED")?;

    let normalized = value.replace(['ı', 'İ'], "i").to_ascii_lowercase();

    match field {
        StatusField::Loan => match normalized.as_str() {
            "a" | "active" => Ok("ACTIVE"),
            "k" | "kapali" | "paid" | "closed" => Ok("CLOSED"),
            _ => Err("UNKNOWN_CATEGORY"),
        },

        StatusField::Installment => match normalized.as_str() {
            "a" | "open" => Ok("OPEN"),
            "k" | "kapali" | "paid" => Ok("PAID"),
            _ => Err("UNKNOWN_CATEGORY"),
        },
    }
}
pub fn normalize_insurance(value: &str) -> Result<bool, &'static str> {
    let value = clean_value(value).ok_or("REQUIRED")?;

    match value.to_ascii_uppercase().as_str() {
        "E" => Ok(true),
        "H" => Ok(false),
        _ => Err("UNKNOWN_CATEGORY"),
    }
}
#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_active_loan() {
        assert_eq!(normalize_status("A", StatusField::Loan), Ok("ACTIVE"));
    }

    #[test]
    fn test_closed_loan() {
        for input in ["K", "Kapalı", "Paid", "CLOSED"] {
            assert_eq!(normalize_status(input, StatusField::Loan), Ok("CLOSED"));
        }
    }

    #[test]
    fn test_open_installment() {
        assert_eq!(normalize_status("A", StatusField::Installment), Ok("OPEN"));
    }

    #[test]
    fn test_paid_installment() {
        for input in ["K", "Kapalı", "Paid", "PAID"] {
            assert_eq!(
                normalize_status(input, StatusField::Installment),
                Ok("PAID")
            );
        }
    }

    #[test]
    fn test_case_insensitive() {
        for input in ["KAPALI", "kapalı", "kapali", "pAiD"] {
            assert_eq!(
                normalize_status(input, StatusField::Installment),
                Ok("PAID")
            );
        }
    }

    #[test]
    fn test_status_with_spaces() {
        assert_eq!(normalize_status("  K  ", StatusField::Loan), Ok("CLOSED"));
    }

    #[test]
    fn test_unknown_category() {
        assert_eq!(
            normalize_status("KPL", StatusField::Loan),
            Err("UNKNOWN_CATEGORY")
        );
    }

    #[test]
    fn test_missing_category() {
        assert_eq!(normalize_status("", StatusField::Loan), Err("REQUIRED"));
    }

    #[test]
    fn test_insurance_included() {
        assert_eq!(normalize_insurance("E"), Ok(true));
        assert_eq!(normalize_insurance(" e "), Ok(true));
    }

    #[test]
    fn test_insurance_excluded() {
        assert_eq!(normalize_insurance("H"), Ok(false));
        assert_eq!(normalize_insurance(" h "), Ok(false));
    }

    #[test]
    fn test_invalid_insurance() {
        assert_eq!(normalize_insurance("X"), Err("UNKNOWN_CATEGORY"));
    }

    #[test]
    fn test_missing_insurance() {
        assert_eq!(normalize_insurance(""), Err("REQUIRED"));
    }
}
