//! Format provider measurements and dates using the report locale and available space.

use super::{AMBER, CLOUD, Frame, Line, Paragraph, RAIN, Rect, line_at};
use ratatui::style::Stylize;

/// Choose the condition icon from its code and daylight state.
pub(super) fn weather_icon(frame: &mut Frame, code: Option<u16>, daylight: bool, area: Rect) {
    let art = icon_art(code, daylight);
    let lines: Vec<_> = art.lines().collect();
    let width = lines.iter().map(|s| s.chars().count()).max().unwrap_or(0) as u16;
    if area.width < width || area.height < lines.len() as u16 {
        frame.render_widget(
            Paragraph::new(symbol(code, daylight)).fg(AMBER).centered(),
            Rect::new(
                area.x,
                area.y + area.height.saturating_sub(1) / 2,
                area.width,
                area.height.min(1),
            ),
        );
        return;
    }
    let rect = Rect::new(
        area.x + area.width.saturating_sub(width) / 2,
        area.y + area.height.saturating_sub(lines.len() as u16) / 2,
        width,
        lines.len() as u16,
    );
    for (y, line) in lines.iter().enumerate() {
        let color = match code {
            Some(0 | 1) => AMBER,
            Some(2) if y < 2 => AMBER,
            Some(51..=99) if y >= 3 => RAIN,
            _ => CLOUD,
        };
        line_at(frame, Line::from(*line).fg(color), rect, y as u16);
    }
}

/// Format a forecast date as a localized weekday label.
pub(super) fn weekday(value: &str) -> Option<String> {
    // Use the Gregorian calendar independently of system locales.
    let year: i32 = value.get(..4)?.parse().ok()?;
    let month: usize = value.get(5..7)?.parse().ok()?;
    let day: i32 = value.get(8..10)?.parse().ok()?;
    if !(1..=12).contains(&month) || !(1..=31).contains(&day) {
        return None;
    }
    let offsets = [0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4];
    let year = year - i32::from(month < 3);
    let index = (year + year / 4 - year / 100 + year / 400 + offsets[month - 1] + day).rem_euclid(7)
        as usize;
    Some(
        [
            crate::tr!("Sunday", "Domingo"),
            crate::tr!("Monday", "Segunda"),
            crate::tr!("Tuesday", "Terça"),
            crate::tr!("Wednesday", "Quarta"),
            crate::tr!("Thursday", "Quinta"),
            crate::tr!("Friday", "Sexta"),
            crate::tr!("Saturday", "Sábado"),
        ][index]
            .to_string(),
    )
}

/// Format an optional measurement with a fallback for missing provider data.
pub(super) fn value(number: Option<f64>, unit: &str) -> String {
    number
        .filter(|v| v.is_finite())
        .map(|v| format!("{v:.0}{unit}"))
        .unwrap_or_else(|| "—".into())
}

/// Extract a short display time from a provider timestamp.
pub(super) fn time(value: &str) -> &str {
    value.get(11..16).filter(|v| v.is_ascii()).unwrap_or("—")
}

/// Format an ISO forecast date for the terminal.
pub(super) fn date(value: &str) -> String {
    match (value.get(8..10), value.get(5..7)) {
        (Some(day), Some(month)) => format!("{day}/{month}"),
        _ => "—".into(),
    }
}

/// Select a compact weather glyph for a limited-width view.
pub(super) fn symbol(code: Option<u16>, daylight: bool) -> &'static str {
    match code {
        Some(0) if !daylight => "☾",
        Some(0 | 1) => "☀",
        Some(2 | 3) => "☁",
        Some(45 | 48) => "≋",
        Some(71..=77 | 85 | 86) => "❄",
        Some(95..=99) => "ϟ",
        Some(51..=82) => "☂",
        _ => "—",
    }
}

/// Return the larger terminal illustration for the requested weather condition.
fn icon_art(code: Option<u16>, daylight: bool) -> &'static str {
    match code {
        Some(0 | 1) if daylight => {
            "   ╲  │  ╱   \n    ▄███▄    \n ── █████ ── \n    ▀███▀    \n   ╱  │  ╲   "
        }
        Some(0 | 1) => "     ▄██▄    \n   ▄██▀      \n   ███       \n   ▀██▄      \n     ▀██▀    ",
        Some(2) if daylight => {
            "   ╲ │ ╱     \n  ─ ▄█▄      \n     ▄███▄   \n ▄█▄██████▄  \n▀███████████▀"
        }
        Some(2 | 3) => "             \n    ▄███▄    \n  ▄███████▄  \n ███████████ \n ▀▀▀▀▀▀▀▀▀▀▀ ",
        Some(45 | 48) => {
            "             \n  ━━━━━━━━━  \n ━━━━━━━━━━━ \n  ━━━━━━━━━  \n ━━━━━━━━━━━ "
        }
        Some(71..=77 | 85 | 86) => {
            "     ▄███▄   \n ▄█▄██████▄  \n▀███████████▀\n   *  *  *   \n    *  *     "
        }
        Some(95..=99) => {
            "     ▄███▄   \n ▄█▄██████▄  \n▀███████████▀\n     ▄█▀     \n    ▀█▄      "
        }
        Some(51..=82) => {
            "     ▄███▄   \n ▄█▄██████▄  \n▀███████████▀\n   ╱  ╱  ╱   \n  ╱  ╱  ╱    "
        }
        _ => "      —      ",
    }
}

/// Render a prominent temperature without losing the report's unit.
pub(super) fn big_temperature(value: &str, unit: &str) -> String {
    let glyphs = [
        ["█▀▀▀█", "█   █", "█   █", "█   █", "█▄▄▄█"],
        ["  ▄█ ", "   █ ", "   █ ", "   █ ", "  ▄█▄"],
        ["▀▀▀▀█", "    █", "█▀▀▀▀", "█    ", "█▄▄▄▄"],
        ["▀▀▀▀█", "    █", " ▀▀▀█", "    █", "▄▄▄▄█"],
        ["█   █", "█   █", "▀▀▀▀█", "    █", "    █"],
        ["█▀▀▀▀", "█    ", "▀▀▀▀█", "    █", "▄▄▄▄█"],
        ["█▀▀▀▀", "█    ", "█▀▀▀█", "█   █", "█▄▄▄█"],
        ["▀▀▀▀█", "    █", "    █", "    █", "    █"],
        ["█▀▀▀█", "█   █", "█▀▀▀█", "█   █", "█▄▄▄█"],
        ["█▀▀▀█", "█   █", "▀▀▀▀█", "    █", "▄▄▄▄█"],
    ];
    (0..5)
        .map(|row| {
            let mut line = String::new();
            for c in value.chars() {
                if let Some(n) = c.to_digit(10) {
                    line.push_str(glyphs[n as usize][row]);
                } else {
                    line.push_str(if row == 2 { "─────" } else { "     " });
                }
                line.push(' ');
            }
            if row == 0 {
                line.push_str(unit);
            }
            line
        })
        .collect::<Vec<_>>()
        .join("\n")
}
