use crate::clean_value;

pub fn normalize_identifier(value: &str) -> Result<&str, &'static str> {
    let value = clean_value(value).ok_or("REQUIRED")?;

    if value.chars().any(char::is_control) {
        return Err("INVALID_IDENTIFIER");
    }

    Ok(value)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_valid_loan_identifier() {
        assert_eq!(normalize_identifier("LOAN_000001"), Ok("LOAN_000001"));
    }

    #[test]
    fn test_valid_customer_identifier() {
        assert_eq!(normalize_identifier("CUST_00001"), Ok("CUST_00001"));
    }

    #[test]
    fn test_preserve_leading_zeros() {
        assert_eq!(normalize_identifier("000123"), Ok("000123"));
    }

    #[test]
    fn test_identifier_with_spaces() {
        assert_eq!(normalize_identifier("  LOAN_000001  "), Ok("LOAN_000001"));
    }

    #[test]
    fn test_missing_identifier() {
        assert_eq!(normalize_identifier(""), Err("REQUIRED"));
    }

    #[test]
    fn test_control_character() {
        assert_eq!(normalize_identifier("LOAN\n001"), Err("INVALID_IDENTIFIER"));
    }

    #[test]
    fn test_preserve_case() {
        assert_eq!(normalize_identifier("Loan_AbC"), Ok("Loan_AbC"));
    }
}
