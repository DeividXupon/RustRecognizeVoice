//! Calendar date arithmetic at navigation boundaries.

use super::*;

/// Given the terminal calendar panel,
/// When navigation crosses a leap day or month boundary,
/// Then only valid dates are selected.
///
/// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/panels/calendar/tests.rs#L35
#[test]
fn calendar_dates_handle_leap_year_and_month_boundaries() {
    assert!(Date::parse("2026-02-29").is_none());
    assert!(Date::parse("1900-02-29").is_none());
    let leap = Date::parse("2000-02-29").unwrap();
    assert_eq!(leap.shift_day(1).unwrap().iso(), "2000-03-01");
    assert_eq!(leap.shift_month(12).unwrap().iso(), "2001-02-28");
    let end = Date::parse("2026-12-31").unwrap();
    assert_eq!(end.shift_day(1).unwrap().iso(), "2027-01-01");
    assert_eq!(
        Date::parse("2027-01-01").unwrap().shift_day(-1).unwrap(),
        end
    );
    assert_eq!(Date::parse("2026-12-25").unwrap().weekday(), 5);
    assert!(Date::parse("1900-01-01").unwrap().shift_day(-1).is_none());
    assert!(Date::parse("2199-12-31").unwrap().shift_day(1).is_none());
}
