use rust_decimal::Decimal;

use crate::clean_value;

pub fn normalize_amount(value: &str) -> Result<Decimal, &'static str> {
    let value = clean_value(value).ok_or("REQUIRED")?;

    let unsigned = value.strip_prefix('-').unwrap_or(value);

    let valid_part = |part: &str| !part.is_empty() && part.bytes().all(|c| c.is_ascii_digit());

    let valid = match unsigned.split_once('.') {
        Some((whole, fraction)) => valid_part(whole) && valid_part(fraction),
        None => valid_part(unsigned),
    };

    if !valid {
        return Err("INVALID_AMOUNT");
    }

    let amount = Decimal::from_str_exact(value).map_err(|_| "AMOUNT_OUT_OF_RANGE")?;

    if amount < Decimal::ZERO {
        return Err("NEGATIVE_AMOUNT");
    }

    Ok(amount.normalize())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_integer_amount() {
        assert_eq!(normalize_amount("15000"), Ok(Decimal::new(15000, 0)));
    }

    #[test]
    fn test_decimal_amount() {
        assert_eq!(normalize_amount("1250.75"), Ok(Decimal::new(125075, 2)));
    }

    #[test]
    fn test_amount_with_spaces() {
        assert_eq!(normalize_amount(" 350.50 "), Ok(Decimal::new(3505, 1)));
    }

    #[test]
    fn test_zero_amount() {
        assert_eq!(normalize_amount("0"), Ok(Decimal::ZERO));
    }

    #[test]
    fn test_negative_amount() {
        assert_eq!(normalize_amount("-500"), Err("NEGATIVE_AMOUNT"));
    }

    #[test]
    fn test_invalid_amount() {
        for input in ["abc", "12.3.4", "NaN", "Infinity", "1e5", "1,000.50", "--5"] {
            assert_eq!(normalize_amount(input), Err("INVALID_AMOUNT"));
        }
    }

    #[test]
    fn test_missing_amount() {
        assert_eq!(normalize_amount(""), Err("REQUIRED"));
    }

    #[test]
    fn test_amount_precision_overflow() {
        assert_eq!(
            normalize_amount("0.00000000000000000000000000001"),
            Err("AMOUNT_OUT_OF_RANGE")
        );
    }
}
