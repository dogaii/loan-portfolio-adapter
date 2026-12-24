use chrono::{Datelike, NaiveDate};

use crate::clean_value;

pub fn normalize_date(value: &str, required: bool) -> Result<Option<String>, &'static str> {
    let value = match clean_value(value) {
        Some(value) => value,
        None if required => return Err("REQUIRED"),
        None => return Ok(None),
    };

    let format = match value.len() {
        8 => "%Y%m%d",
        10 if value.contains('.') => "%d.%m.%Y",
        10 if value.contains('-') => "%Y-%m-%d",
        _ => return Err("INVALID_DATE"),
    };

    let date = NaiveDate::parse_from_str(value, format).map_err(|_| "INVALID_DATE")?;

    if !(1..=9999).contains(&date.year()) || date.format(format).to_string() != value {
        return Err("INVALID_DATE");
    }

    Ok(Some(date.to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_supported_date_formats() {
        for input in ["20240115", "15.01.2024", "2024-01-15"] {
            assert_eq!(
                normalize_date(input, true),
                Ok(Some("2024-01-15".to_string()))
            );
        }
    }

    #[test]
    fn test_invalid_calendar_dates() {
        for input in ["20240230", "29.02.2023", "2024-13-01", "0000-01-01"] {
            assert_eq!(normalize_date(input, true), Err("INVALID_DATE"));
        }
    }

    #[test]
    fn test_leap_year() {
        assert_eq!(
            normalize_date("29.02.2024", true),
            Ok(Some("2024-02-29".to_string()))
        );
    }

    #[test]
    fn test_required_missing_date() {
        assert_eq!(normalize_date("   ", true), Err("REQUIRED"));
    }

    #[test]
    fn test_optional_missing_date() {
        assert_eq!(normalize_date("", false), Ok(None));
    }

    #[test]
    fn test_invalid_optional_date() {
        assert_eq!(normalize_date("invalid", false), Err("INVALID_DATE"));
    }

    #[test]
    fn test_unsupported_format() {
        for input in ["01/15/2024", "2024-1-5", "15-01-2024"] {
            assert_eq!(normalize_date(input, true), Err("INVALID_DATE"));
        }
    }
}
