//! Render current conditions, measurement units and supporting weather metrics.

use super::surface;
use super::{
    ACCENT, Constraint, DIVIDER, Frame, Layout, Line, MUTED, PANEL, Paragraph, Rect, Span, TEXT,
    WeatherReport, big_temperature, date, line_at, time, value, weather_icon,
};
use ratatui::style::Stylize;

/// Render the current temperature, conditions and location as the principal forecast.
pub(super) fn hero(frame: &mut Frame, data: &WeatherReport, area: Rect) {
    line_at(
        frame,
        Line::from(data.location.clone()).fg(TEXT).bold(),
        area,
        0,
    );
    line_at(
        frame,
        Line::from(crate::trf!(
            "{} · {} · local time",
            "{} · {} · horário local",
            date(&data.updated_at),
            time(&data.updated_at)
        ))
        .fg(MUTED),
        area,
        1,
    );
    let visual_top = if area.height <= 10 { 2 } else { 3 };
    let visual = Rect::new(
        area.x,
        area.y + visual_top,
        area.width,
        area.height.saturating_sub(visual_top + 2),
    );
    let [temp, icon] =
        Layout::horizontal([Constraint::Percentage(60), Constraint::Percentage(40)]).areas(visual);
    let temperature = value(data.temperature, "");
    let big = big_temperature(&temperature, data.units.temperature());
    let required_width = big.lines().map(|l| l.chars().count()).max().unwrap_or(0) as u16;
    if temp.width >= required_width && temp.height >= 5 {
        let rect = Rect::new(
            temp.x,
            temp.y + temp.height.saturating_sub(5) / 2,
            temp.width,
            5,
        );
        frame.render_widget(Paragraph::new(big).fg(TEXT).centered(), rect);
    } else {
        let rect = Rect::new(temp.x, temp.y + temp.height / 2, temp.width, 1);
        frame.render_widget(
            Paragraph::new(format!("{temperature} {}", data.units.temperature()))
                .fg(TEXT)
                .bold()
                .centered(),
            rect,
        );
    }
    weather_icon(frame, data.code, data.is_day, icon);
    line_at(
        frame,
        Line::from(crate::trf!("Now · {}", "Agora · {}", data.condition))
            .fg(ACCENT)
            .centered(),
        area,
        area.height.saturating_sub(2),
    );
    if let Some(today) = data.daily.first() {
        line_at(
            frame,
            Line::from(crate::trf!(
                "Today  {} / {}",
                "Hoje  {} / {}",
                value(today.minimum, "°"),
                value(today.maximum, "°")
            ))
            .fg(MUTED)
            .centered(),
            area,
            area.height.saturating_sub(1),
        );
    }
}

/// Format supporting measurements in the units identified by the report.
pub(super) fn metrics(frame: &mut Frame, data: &WeatherReport, area: Rect) {
    let area = surface(frame, area, PANEL);
    line_at(
        frame,
        Line::from(crate::tr!("CURRENT CONDITIONS", "CONDIÇÕES AGORA"))
            .fg(MUTED)
            .bold(),
        area,
        0,
    );
    let items = [
        (
            crate::tr!("Feels like", "Sensação térmica"),
            value(data.apparent_temperature, data.units.temperature()),
            None,
        ),
        (
            crate::tr!("Rain · this hour", "Chuva · nesta hora"),
            value(data.probability, "%"),
            data.probability,
        ),
        (
            crate::tr!("Wind", "Vento"),
            value(data.wind_speed, data.units.wind()),
            None,
        ),
        (
            crate::tr!("Humidity", "Umidade"),
            value(data.humidity, "%"),
            data.humidity,
        ),
        (
            crate::tr!("UV index", "Índice UV"),
            value(data.uv_index, ""),
            data.uv_index.map(|v| v / 11.0 * 100.0),
        ),
    ];
    let step = if area.height >= 12 { 2 } else { 1 };
    for (i, (label, number, percent)) in items.iter().enumerate() {
        let y = 2 + i as u16 * step;
        let [label_area, number_area] =
            Layout::horizontal([Constraint::Min(0), Constraint::Length(9)]).areas(area);
        line_at(frame, Line::from(*label).fg(MUTED), label_area, y);
        line_at(
            frame,
            Line::from(number.clone()).fg(TEXT).bold().right_aligned(),
            number_area,
            y,
        );
        if step > 1 && y + 1 < area.height {
            if let Some(percent) = percent {
                let filled = (percent.clamp(0.0, 100.0) / 100.0 * 12.0).round() as usize;
                line_at(
                    frame,
                    Line::from(vec![
                        Span::styled("━".repeat(filled), ratatui::style::Style::new().fg(ACCENT)),
                        Span::styled(
                            "━".repeat(12 - filled),
                            ratatui::style::Style::new().fg(DIVIDER),
                        ),
                    ])
                    .right_aligned(),
                    area,
                    y + 1,
                );
            } else {
                line_at(
                    frame,
                    Line::from("─".repeat(area.width as usize)).fg(DIVIDER),
                    area,
                    y + 1,
                );
            }
        }
    }
    if area.height >= 15 {
        line_at(
            frame,
            Line::from(data.timezone.clone()).fg(MUTED),
            area,
            area.height - 1,
        );
    }
}
