use crate::clean_value;

pub fn normalize_integer(
    value: &str,
    minimum: i32,
    required: bool,
) -> Result<Option<i32>, &'static str> {
    let value = match clean_value(value) {
        Some(value) => value,
        None if required => return Err("REQUIRED"),
        None => return Ok(None),
    };

    let number = value.parse::<i32>().map_err(|_| "INVALID_INTEGER")?;

    if number < minimum {
        return Err("INTEGER_OUT_OF_RANGE");
    }

    Ok(Some(number))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_valid_integer() {
        assert_eq!(normalize_integer("12", 0, true), Ok(Some(12)));
    }

    #[test]
    fn test_zero_allowed() {
        assert_eq!(normalize_integer("0", 0, true), Ok(Some(0)));
    }

    #[test]
    fn test_negative_integer() {
        assert_eq!(
            normalize_integer("-1", 0, true),
            Err("INTEGER_OUT_OF_RANGE")
        );
    }

    #[test]
    fn test_invalid_installment_number() {
        assert_eq!(normalize_integer("0", 1, true), Err("INTEGER_OUT_OF_RANGE"));
    }

    #[test]
    fn test_decimal_rejected() {
        assert_eq!(normalize_integer("2.5", 0, true), Err("INVALID_INTEGER"));
    }

    #[test]
    fn test_optional_integer() {
        assert_eq!(normalize_integer("", 0, false), Ok(None));
    }

    #[test]
    fn test_required_integer() {
        assert_eq!(normalize_integer("", 0, true), Err("REQUIRED"));
    }

    #[test]
    fn test_integer_overflow() {
        assert_eq!(
            normalize_integer("2147483648", 0, true),
            Err("INVALID_INTEGER")
        );
    }
}
