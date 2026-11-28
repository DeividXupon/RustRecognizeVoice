//! Lay out hourly and daily forecasts for wide and constrained terminals.

use super::surface;
use super::{
    ACCENT, AMBER, Block, CARD, Constraint, Frame, Layout, Line, MUTED, Margin, PANEL, Paragraph,
    RAIN, Rect, SELECTED, TEXT, WeatherReport, date, line_at, symbol, time, value, weather_icon,
    weekday,
};
use ratatui::style::Stylize;

/// Render hourly conditions for the selected local date.
pub(super) fn hours(frame: &mut Frame, data: &WeatherReport, area: Rect) {
    line_at(
        frame,
        Line::from(crate::trf!(
            "HOURLY · {}",
            "POR HORA · {}",
            date(&data.selected_date)
        ))
        .fg(MUTED)
        .bold(),
        area,
        0,
    );
    let today = data.selected_date == data.updated_at.get(..10).unwrap_or("");
    let now_hour = data.updated_at.get(..13).unwrap_or("");
    let count = if area.width < 36 { 3 } else { 4 };
    let entries: Vec<_> = data
        .hourly
        .iter()
        .filter(|h| !today || h.time.get(..13).unwrap_or("") >= now_hour)
        .take(count)
        .collect();
    if entries.is_empty() {
        line_at(
            frame,
            Line::from(crate::tr!("No hourly data", "Sem dados por hora")).fg(MUTED),
            area,
            2,
        );
        return;
    }
    let top = u16::from(area.height >= 7) + 1;
    let row = Rect::new(
        area.x,
        area.y + top,
        area.width,
        area.height.saturating_sub(top),
    );
    let cards = Layout::horizontal(vec![
        Constraint::Ratio(1, entries.len() as u32);
        entries.len()
    ])
    .spacing(1)
    .split(row);
    for (i, (hour, rect)) in entries.iter().zip(cards.iter()).enumerate() {
        frame.render_widget(Block::new().bg(if i == 0 { SELECTED } else { CARD }), *rect);
        let card = rect.inner(Margin::new(0, u16::from(rect.height >= 6)));
        line_at(
            frame,
            Line::from(time(&hour.time))
                .fg(if i == 0 { TEXT } else { MUTED })
                .centered(),
            card,
            0,
        );
        if card.height >= 4 {
            line_at(
                frame,
                Line::from(symbol(hour.code, hour.is_day))
                    .fg(AMBER)
                    .centered(),
                card,
                1,
            );
        }
        line_at(
            frame,
            Line::from(value(hour.temperature, "°"))
                .fg(TEXT)
                .bold()
                .centered(),
            card,
            card.height.saturating_sub(2).max(1),
        );
        if card.height >= 3 {
            line_at(
                frame,
                Line::from(value(hour.probability, "%")).fg(RAIN).centered(),
                card,
                card.height - 1,
            );
        }
    }
}

/// Render sunrise and sunset from the selected day's forecast.
pub(super) fn sun(frame: &mut Frame, data: &WeatherReport, area: Rect) {
    let selected = data.daily.iter().find(|d| d.date == data.selected_date);
    let [rise, set] = Layout::horizontal([Constraint::Percentage(50), Constraint::Percentage(50)])
        .spacing(1)
        .areas(area);
    for (rect, heading, instant, icon) in [
        (
            rise,
            crate::tr!("Sunrise", "Nascer do sol"),
            selected.map(|d| d.sunrise.as_str()).unwrap_or(""),
            "↗",
        ),
        (
            set,
            crate::tr!("Sunset", "Pôr do sol"),
            selected.map(|d| d.sunset.as_str()).unwrap_or(""),
            "↘",
        ),
    ] {
        let rect = surface(frame, rect, CARD);
        let [glyph, text] =
            Layout::horizontal([Constraint::Length(3), Constraint::Min(0)]).areas(rect);
        line_at(frame, Line::from(icon).fg(AMBER), glyph, 0);
        line_at(frame, Line::from(heading).fg(MUTED), text, 0);
        line_at(frame, Line::from(time(instant)).fg(TEXT).bold(), text, 1);
    }
}

/// Render daily ranges, precipitation and conditions in chronological order.
pub(super) fn days(frame: &mut Frame, data: &WeatherReport, area: Rect) {
    frame.render_widget(Block::new().bg(PANEL).fg(TEXT), area);
    let area = area.inner(Margin::new(
        2.min(area.width / 4),
        u16::from(area.height >= 9),
    ));
    line_at(
        frame,
        Line::from(if area.width >= 36 {
            crate::tr!("FORECAST · COMING DAYS", "PREVISÃO · PRÓXIMOS DIAS")
        } else {
            crate::tr!("FORECAST", "PREVISÃO")
        })
        .fg(MUTED)
        .bold(),
        area,
        0,
    );
    let entries: Vec<_> = data
        .daily
        .iter()
        .filter(|d| d.date >= data.selected_date)
        .take(3)
        .collect();
    if entries.is_empty() {
        return;
    }
    let top = if area.height >= 7 { 2 } else { 1 };
    let row = Rect::new(
        area.x,
        area.y + top,
        area.width,
        area.height.saturating_sub(top),
    );
    let cards = Layout::horizontal(vec![
        Constraint::Ratio(1, entries.len() as u32);
        entries.len()
    ])
    .spacing(1)
    .split(row);
    for (day, rect) in entries.iter().zip(cards.iter()) {
        frame.render_widget(Block::new().bg(CARD), *rect);
        let card = rect.inner(Margin::new(0, u16::from(rect.height >= 7)));
        let label = if day.date == data.updated_at.get(..10).unwrap_or("") {
            crate::tr!("Today", "Hoje").to_string()
        } else if card.width >= 11 {
            weekday(&day.date).unwrap_or_else(|| date(&day.date))
        } else {
            date(&day.date)
        };
        line_at(frame, Line::from(label).fg(TEXT).bold().centered(), card, 0);
        if card.height >= 9 {
            line_at(
                frame,
                Line::from(date(&day.date)).fg(MUTED).centered(),
                card,
                1,
            );
            let art = Rect::new(
                card.x,
                card.y + 2,
                card.width,
                card.height.saturating_sub(5),
            );
            weather_icon(frame, day.code, true, art);
        } else if card.height >= 5 {
            line_at(
                frame,
                Line::from(symbol(day.code, true)).fg(AMBER).centered(),
                card,
                2,
            );
        }
        if card.height >= 12 {
            line_at(
                frame,
                Line::from(day.condition.clone()).fg(MUTED).centered(),
                card,
                card.height - 4,
            );
        }
        line_at(
            frame,
            Line::from(format!(
                "{} / {}",
                value(day.minimum, "°"),
                value(day.maximum, "°")
            ))
            .fg(TEXT)
            .bold()
            .centered(),
            card,
            card.height.saturating_sub(2).max(1),
        );
        if card.height >= 3 {
            line_at(
                frame,
                Line::from(crate::trf!(
                    "{} rain",
                    "{} chuva",
                    value(day.probability, "%")
                ))
                .fg(RAIN)
                .centered(),
                card,
                card.height - 1,
            );
        }
    }
}

/// Fit the most important forecast values into a narrower viewport.
pub(super) fn compact(frame: &mut Frame, data: &WeatherReport, area: Rect) {
    let area = surface(frame, area, PANEL);
    let mut lines = vec![
        Line::from(data.location.clone()).bold(),
        Line::from(format!(
            "{} · {}",
            date(&data.updated_at),
            time(&data.updated_at)
        ))
        .fg(MUTED),
        Line::from(format!(
            "{}  {}  {}",
            symbol(data.code, data.is_day),
            value(data.temperature, data.units.temperature()),
            data.condition
        ))
        .fg(ACCENT)
        .bold(),
        Line::from(crate::trf!(
            "Feels like {} · Humidity {}",
            "Sensação {} · Umidade {}",
            value(data.apparent_temperature, data.units.temperature()),
            value(data.humidity, "%")
        )),
        Line::from(crate::trf!(
            "Wind {} · Rain {}",
            "Vento {} · Chuva {}",
            value(data.wind_speed, data.units.wind()),
            value(data.probability, "%")
        )),
        Line::from(crate::trf!(
            "UV index {}",
            "Índice UV {}",
            value(data.uv_index, "")
        )),
        Line::from(""),
        Line::from(crate::tr!(
            "FORECAST · LOW / HIGH · RAIN",
            "PREVISÃO · MÍN / MÁX · CHUVA"
        ))
        .fg(MUTED),
    ];
    for day in data
        .daily
        .iter()
        .filter(|d| d.date >= data.selected_date)
        .take(3)
    {
        lines.push(Line::from(format!(
            "{}  {} / {}  {}",
            date(&day.date),
            value(day.minimum, "°"),
            value(day.maximum, "°"),
            value(day.probability, "%")
        )));
    }
    if area.height >= 17 {
        lines.push(Line::from(""));
        lines.push(
            Line::from(crate::trf!(
                "HOURLY · {}",
                "POR HORA · {}",
                date(&data.selected_date)
            ))
            .fg(MUTED),
        );
        for h in data
            .hourly
            .iter()
            .filter(|h| {
                data.selected_date != data.updated_at.get(..10).unwrap_or("")
                    || h.time.get(..13).unwrap_or("") >= data.updated_at.get(..13).unwrap_or("")
            })
            .take(3)
        {
            lines.push(Line::from(format!(
                "{}  {}  {}  {}",
                time(&h.time),
                value(h.temperature, "°"),
                value(h.probability, "%"),
                h.condition
            )));
        }
    }
    frame.render_widget(Paragraph::new(lines), area);
}
