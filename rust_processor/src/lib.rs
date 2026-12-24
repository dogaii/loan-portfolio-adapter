pub mod amounts;
pub mod categories;
pub mod dates;
pub mod fields;
pub mod identifiers;
pub mod integers;
pub mod processor;
pub mod protocol;
pub mod rates;
pub mod schema;
pub mod warnings;

pub fn clean_value(value: &str) -> Option<&str> {
    let trimmed = value.trim();

    if trimmed.is_empty() {
        None
    } else {
        Some(trimmed)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_empty_value() {
        assert_eq!(clean_value(""), None);
        assert_eq!(clean_value("   "), None);
    }

    #[test]
    fn test_trim_value() {
        assert_eq!(clean_value("  BANK001  "), Some("BANK001"));
    }

    #[test]
    fn test_zero_is_valid() {
        assert_eq!(clean_value("0"), Some("0"));
    }
}
