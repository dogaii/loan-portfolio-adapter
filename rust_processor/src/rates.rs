use rust_decimal::Decimal;
use serde::Deserialize;

use crate::clean_value;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum BareRateUnit {
    PercentPoints,
    Fraction,
}

pub fn normalize_rate(value: &str, unit: BareRateUnit) -> Result<Decimal, &'static str> {
    let value = clean_value(value).ok_or("REQUIRED")?;

    let (number, shift) = if let Some(raw) = value.strip_suffix('%') {
        (raw.trim(), 2)
    } else if value.to_ascii_lowercase().ends_with("bps") {
        (value[..value.len() - 3].trim(), 4)
    } else {
        match unit {
            BareRateUnit::PercentPoints => (value, 2),
            BareRateUnit::Fraction => (value, 0),
        }
    };

    if !number
        .bytes()
        .all(|c| c.is_ascii_digit() || c == b'.' || c == b'-')
    {
        return Err("INVALID_RATE");
    }

    let mut rate = Decimal::from_str_exact(number)
        .map_err(|_| "INVALID_RATE")?
        .normalize();

    if rate < Decimal::ZERO {
        return Err("NEGATIVE_RATE");
    }

    rate.set_scale(rate.scale() + shift)
        .map_err(|_| "RATE_PRECISION_EXCEEDED")?;

    Ok(rate.normalize())
}
pub fn normalize_probability(value: &str) -> Result<Decimal, &'static str> {
    let probability = normalize_rate(value, BareRateUnit::Fraction)?;

    if probability > Decimal::ONE {
        return Err("PROBABILITY_OUT_OF_RANGE");
    }

    Ok(probability)
}
#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_percentage() {
        assert_eq!(
            normalize_rate("18.5%", BareRateUnit::Fraction),
            Ok(Decimal::new(185, 3))
        );
    }

    #[test]
    fn test_basis_points() {
        assert_eq!(
            normalize_rate("1850 bps", BareRateUnit::Fraction),
            Ok(Decimal::new(185, 3))
        );
    }

    #[test]
    fn test_decimal_fraction() {
        assert_eq!(
            normalize_rate("0.185", BareRateUnit::Fraction),
            Ok(Decimal::new(185, 3))
        );
    }

    #[test]
    fn test_percentage_points() {
        assert_eq!(
            normalize_rate("50.67", BareRateUnit::PercentPoints),
            Ok(Decimal::new(5067, 4))
        );
    }

    #[test]
    fn test_zero_rate() {
        assert_eq!(
            normalize_rate("0", BareRateUnit::PercentPoints),
            Ok(Decimal::ZERO)
        );
    }

    #[test]
    fn test_negative_rate() {
        assert_eq!(
            normalize_rate("-5%", BareRateUnit::Fraction),
            Err("NEGATIVE_RATE")
        );
    }

    #[test]
    fn test_invalid_rate() {
        assert_eq!(
            normalize_rate("abc", BareRateUnit::Fraction),
            Err("INVALID_RATE")
        );
    }

    #[test]
    fn test_missing_rate() {
        assert_eq!(normalize_rate("", BareRateUnit::Fraction), Err("REQUIRED"));
    }

    #[test]
    fn test_ambiguous_rate_units() {
        assert_eq!(
            normalize_rate("0.185", BareRateUnit::PercentPoints),
            Ok(Decimal::new(185, 5))
        );
    }
    #[test]
    fn test_probability_fraction() {
        assert_eq!(normalize_probability("0.0217"), Ok(Decimal::new(217, 4)));
    }

    #[test]
    fn test_probability_percentage() {
        assert_eq!(normalize_probability("25%"), Ok(Decimal::new(25, 2)));

        assert_eq!(normalize_probability("2500 bps"), Ok(Decimal::new(25, 2)));
    }

    #[test]
    fn test_probability_out_of_range() {
        for input in ["1.5", "150%", "10001 bps"] {
            assert_eq!(
                normalize_probability(input),
                Err("PROBABILITY_OUT_OF_RANGE")
            );
        }
    }

    #[test]
    fn test_probability_boundaries() {
        assert_eq!(normalize_probability("0"), Ok(Decimal::ZERO));

        assert_eq!(normalize_probability("1"), Ok(Decimal::ONE));

        assert_eq!(normalize_probability("-0.2"), Err("NEGATIVE_RATE"));
    }
}
