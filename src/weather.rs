use crate::ui::{AMBER, MUTED, TEXT, line_at};
use crate::worker::ResearchPhase;
use ratatui::{
    Frame,
    layout::{Constraint, Layout, Margin, Rect},
    style::{Color, Stylize},
    text::{Line, Span},
    widgets::{Block, Clear, Paragraph, Wrap},
};
use serde::Deserialize;

const BACKGROUND: Color = Color::Rgb(20, 20, 20);
const PANEL: Color = Color::Rgb(28, 28, 28);
const CARD: Color = Color::Rgb(36, 36, 36);
const SELECTED: Color = Color::Rgb(44, 44, 44);
const DIVIDER: Color = Color::Rgb(52, 52, 52);
const RAIN: Color = Color::Rgb(143, 180, 195);
const CLOUD: Color = Color::Rgb(208, 213, 219);
const ACCENT: Color = Color::Rgb(194, 179, 217);

#[derive(Debug, Deserialize)]
pub struct WeatherHour {
    pub time: String,
    pub temperature: Option<f64>,
    pub probability: Option<f64>,
    pub condition: String,
    pub code: Option<u16>,
    pub is_day: bool,
}

#[derive(Debug, Deserialize)]
pub struct WeatherDay {
    pub date: String,
    pub minimum: Option<f64>,
    pub maximum: Option<f64>,
    pub probability: Option<f64>,
    pub sunrise: String,
    pub sunset: String,
    pub condition: String,
    pub code: Option<u16>,
}

#[derive(Debug, Deserialize)]
pub struct WeatherReport {
    pub location: String,
    pub timezone: String,
    pub updated_at: String,
    pub selected_date: String,
    pub temperature: Option<f64>,
    pub apparent_temperature: Option<f64>,
    pub humidity: Option<f64>,
    pub wind_speed: Option<f64>,
    pub probability: Option<f64>,
    pub uv_index: Option<f64>,
    pub condition: String,
    pub code: Option<u16>,
    pub is_day: bool,
    pub hourly: Vec<WeatherHour>,
    pub daily: Vec<WeatherDay>,
}

pub struct WeatherPanel {
    pub request_id: u64,
    pub visible: bool,
    pub phase: ResearchPhase,
    pub message: String,
    pub data: Option<WeatherReport>,
}

pub fn draw(frame: &mut Frame, panel: &WeatherPanel, app: &crate::app::App) {
    let screen = frame.area();
    frame.render_widget(Clear, screen);
    frame.render_widget(Block::new().bg(Color::Rgb(14, 14, 14)), screen);
    let area = screen.inner(Margin::new(
        u16::from(screen.width >= 42) * 2,
        u16::from(screen.height >= 20),
    ));
    frame.render_widget(Block::new().bg(BACKGROUND).fg(TEXT), area);
    let inner = area.inner(Margin::new(u16::from(area.width > 4), 0));
    let [heading, content, footer] = Layout::vertical([
        Constraint::Length(2),
        Constraint::Min(0),
        Constraint::Length(1),
    ])
    .areas(inner);
    line_at(
        frame,
        Line::from(vec![
            Span::styled(" ◈ ", ratatui::style::Style::new().fg(ACCENT)),
            Span::styled("TEMPO", ratatui::style::Style::new().fg(TEXT).bold()),
            Span::styled("  /  Open-Meteo", ratatui::style::Style::new().fg(MUTED)),
        ]),
        heading,
        0,
    );
    crate::ui::draw_audio_strip(frame, app, heading);
    if heading.width >= 72
        && let Some(data) = &panel.data
    {
        line_at(
            frame,
            Line::from(format!("Atualizado às {}  ", time(&data.updated_at)))
                .fg(MUTED)
                .right_aligned(),
            heading,
            0,
        );
    }
    let mut keys = vec![
        Span::styled(" Esc ", ratatui::style::Style::new().bg(CARD).fg(TEXT)),
        Span::raw(" fechar"),
    ];
    if footer.width >= 40 {
        keys.extend([
            Span::raw("   "),
            Span::styled(" W ", ratatui::style::Style::new().bg(CARD).fg(TEXT)),
            Span::raw(" reabrir"),
        ]);
    }
    if footer.width >= 62 {
        keys.extend([
            Span::raw("   "),
            Span::styled(" Espaço ", ratatui::style::Style::new().bg(CARD).fg(TEXT)),
            Span::raw(" parar voz"),
        ]);
    }
    line_at(frame, Line::from(keys).fg(MUTED), footer, 0);
    if footer.width >= 94 {
        line_at(
            frame,
            Line::from("PREVISÃO LOCAL · °C · km/h ")
                .fg(MUTED)
                .right_aligned(),
            footer,
            0,
        );
    }
    if let Some(data) = &panel.data {
        if content.width >= 86 && content.height >= 23 {
            wide(frame, data, content);
        } else if content.width >= 68 && content.height >= 18 {
            medium(frame, data, content);
        } else if content.width >= 38 && content.height >= 17 {
            narrow(frame, data, content);
        } else {
            compact(frame, data, content);
        }
    } else {
        let area = surface(frame, content, PANEL);
        let center = Rect::new(
            area.x,
            area.y + area.height.saturating_sub(7) / 2,
            area.width,
            area.height.min(7),
        );
        let error = panel.phase == ResearchPhase::Error;
        frame.render_widget(
            Paragraph::new(vec![
                Line::from(if error { "· · ·" } else { "◌" }).fg(ACCENT),
                Line::from(""),
                Line::from(if error {
                    "Consulta indisponível"
                } else {
                    "Buscando a previsão"
                })
                .fg(TEXT)
                .bold(),
                Line::from(""),
                Line::from(panel.message.clone()).fg(MUTED),
            ])
            .wrap(Wrap { trim: true })
            .centered(),
            center,
        );
    }
}

fn surface(frame: &mut Frame, area: Rect, color: Color) -> Rect {
    frame.render_widget(Block::new().bg(color).fg(TEXT), area);
    area.inner(Margin::new(
        2.min(area.width / 4),
        u16::from(area.height >= 4),
    ))
}

fn wide(frame: &mut Frame, data: &WeatherReport, area: Rect) {
    let [left, right] =
        Layout::horizontal([Constraint::Percentage(49), Constraint::Percentage(51)])
            .spacing(2)
            .areas(area);
    let left = surface(frame, left, PANEL);
    let hours_height = if left.height >= 28 { 9 } else { 7 };
    let [hero_area, hours_area, sun_area] = Layout::vertical([
        Constraint::Min(9),
        Constraint::Length(hours_height),
        Constraint::Length(4),
    ])
    .spacing(1)
    .areas(left);
    hero(frame, data, hero_area);
    hours(frame, data, hours_area);
    sun(frame, data, sun_area);
    let [details, forecast] =
        Layout::vertical([Constraint::Percentage(49), Constraint::Percentage(51)])
            .spacing(1)
            .areas(right);
    metrics(frame, data, details);
    days(frame, data, forecast);
}

fn medium(frame: &mut Frame, data: &WeatherReport, area: Rect) {
    let [top, bottom] = Layout::vertical([Constraint::Length(12), Constraint::Min(5)])
        .spacing(1)
        .areas(area);
    let [summary, details] =
        Layout::horizontal([Constraint::Percentage(52), Constraint::Percentage(48)])
            .spacing(1)
            .areas(top);
    let summary = surface(frame, summary, PANEL);
    hero(frame, data, summary);
    metrics(frame, data, details);
    let [hourly, daily] =
        Layout::horizontal([Constraint::Percentage(43), Constraint::Percentage(57)])
            .spacing(1)
            .areas(bottom);
    let hourly = surface(frame, hourly, PANEL);
    hours(frame, data, hourly);
    days(frame, data, daily);
}

fn narrow(frame: &mut Frame, data: &WeatherReport, area: Rect) {
    frame.render_widget(Block::new().bg(PANEL).fg(TEXT), area);
    let [summary, details, forecast] = Layout::vertical([
        Constraint::Min(9),
        Constraint::Length(3),
        Constraint::Length(5),
    ])
    .areas(area);
    hero(frame, data, summary.inner(Margin::new(2, 0)));
    let details = details.inner(Margin::new(2, 0));
    for (y, text) in [
        format!(
            "Sensação {} · Umidade {}",
            value(data.apparent_temperature, "°"),
            value(data.humidity, "%")
        ),
        format!(
            "Vento {} · UV {}",
            value(data.wind_speed, " km/h"),
            value(data.uv_index, "")
        ),
        format!("Chuva nesta hora {}", value(data.probability, "%")),
    ]
    .into_iter()
    .enumerate()
    {
        line_at(frame, Line::from(text).fg(MUTED), details, y as u16);
    }
    days(frame, data, forecast);
}

fn hero(frame: &mut Frame, data: &WeatherReport, area: Rect) {
    line_at(
        frame,
        Line::from(data.location.clone()).fg(TEXT).bold(),
        area,
        0,
    );
    line_at(
        frame,
        Line::from(format!(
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
    let big = big_temperature(&temperature);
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
            Paragraph::new(format!("{temperature} °C"))
                .fg(TEXT)
                .bold()
                .centered(),
            rect,
        );
    }
    weather_icon(frame, data.code, data.is_day, icon);
    line_at(
        frame,
        Line::from(format!("Agora · {}", data.condition))
            .fg(ACCENT)
            .centered(),
        area,
        area.height.saturating_sub(2),
    );
    if let Some(today) = data.daily.first() {
        line_at(
            frame,
            Line::from(format!(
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

fn metrics(frame: &mut Frame, data: &WeatherReport, area: Rect) {
    let area = surface(frame, area, PANEL);
    line_at(
        frame,
        Line::from("CONDIÇÕES AGORA").fg(MUTED).bold(),
        area,
        0,
    );
    let items = [
        (
            "Sensação térmica",
            value(data.apparent_temperature, "°C"),
            None,
        ),
        (
            "Chuva · nesta hora",
            value(data.probability, "%"),
            data.probability,
        ),
        ("Vento", value(data.wind_speed, " km/h"), None),
        ("Umidade", value(data.humidity, "%"), data.humidity),
        (
            "Índice UV",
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

fn hours(frame: &mut Frame, data: &WeatherReport, area: Rect) {
    line_at(
        frame,
        Line::from(format!("POR HORA · {}", date(&data.selected_date)))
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
        line_at(frame, Line::from("Sem dados por hora").fg(MUTED), area, 2);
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

fn sun(frame: &mut Frame, data: &WeatherReport, area: Rect) {
    let selected = data.daily.iter().find(|d| d.date == data.selected_date);
    let [rise, set] = Layout::horizontal([Constraint::Percentage(50), Constraint::Percentage(50)])
        .spacing(1)
        .areas(area);
    for (rect, heading, instant, icon) in [
        (
            rise,
            "Nascer do sol",
            selected.map(|d| d.sunrise.as_str()).unwrap_or(""),
            "↗",
        ),
        (
            set,
            "Pôr do sol",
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

fn days(frame: &mut Frame, data: &WeatherReport, area: Rect) {
    frame.render_widget(Block::new().bg(PANEL).fg(TEXT), area);
    let area = area.inner(Margin::new(
        2.min(area.width / 4),
        u16::from(area.height >= 9),
    ));
    line_at(
        frame,
        Line::from(if area.width >= 36 {
            "PREVISÃO · PRÓXIMOS DIAS"
        } else {
            "PREVISÃO"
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
            "Hoje".to_string()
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
                Line::from(format!("{} chuva", value(day.probability, "%")))
                    .fg(RAIN)
                    .centered(),
                card,
                card.height - 1,
            );
        }
    }
}

fn compact(frame: &mut Frame, data: &WeatherReport, area: Rect) {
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
            value(data.temperature, "°C"),
            data.condition
        ))
        .fg(ACCENT)
        .bold(),
        Line::from(format!(
            "Sensação {} · Umidade {}",
            value(data.apparent_temperature, "°C"),
            value(data.humidity, "%")
        )),
        Line::from(format!(
            "Vento {} · Chuva {}",
            value(data.wind_speed, " km/h"),
            value(data.probability, "%")
        )),
        Line::from(format!("Índice UV {}", value(data.uv_index, ""))),
        Line::from(""),
        Line::from("PREVISÃO · MÍN / MÁX · CHUVA").fg(MUTED),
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
        lines.push(Line::from(format!("POR HORA · {}", date(&data.selected_date))).fg(MUTED));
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

fn weather_icon(frame: &mut Frame, code: Option<u16>, daylight: bool, area: Rect) {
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

fn weekday(value: &str) -> Option<String> {
    // Calendário gregoriano, sem locale do sistema ou dependência adicional.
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
            "Domingo", "Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado",
        ][index]
            .to_string(),
    )
}

fn value(number: Option<f64>, unit: &str) -> String {
    number
        .filter(|v| v.is_finite())
        .map(|v| format!("{v:.0}{unit}"))
        .unwrap_or_else(|| "—".into())
}

fn time(value: &str) -> &str {
    value.get(11..16).filter(|v| v.is_ascii()).unwrap_or("—")
}
fn date(value: &str) -> String {
    match (value.get(8..10), value.get(5..7)) {
        (Some(day), Some(month)) => format!("{day}/{month}"),
        _ => "—".into(),
    }
}
fn symbol(code: Option<u16>, daylight: bool) -> &'static str {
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
fn big_temperature(value: &str) -> String {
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
                line.push_str("°C");
            }
            line
        })
        .collect::<Vec<_>>()
        .join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{app::App, cli::Args, worker::WorkerEvent};
    use clap::Parser;
    use ratatui::{Terminal, backend::TestBackend};
    use std::time::Instant;

    fn report() -> WeatherReport {
        serde_json::from_str(include_str!("../tests/fixtures/weather.json")).unwrap()
    }

    fn message(id: u64, phase: ResearchPhase) -> WorkerEvent {
        WorkerEvent::Weather {
            id,
            phase,
            message: "Consultando…".into(),
            data: (phase == ResearchPhase::Done).then(report),
        }
    }

    #[test]
    fn dismiss_during_fetch_stays_closed_on_result_and_new_request_reopens() {
        let mut app = App::new(&Args::parse_from(["xupon"]));
        app.detections = 7;
        let now = Instant::now();
        app.handle(message(7, ResearchPhase::Searching), now);
        assert!(app.weather.as_ref().unwrap().visible);
        assert!(app.close_weather());
        app.handle(message(7, ResearchPhase::Done), now);
        assert!(!app.weather.as_ref().unwrap().visible);
        assert!(app.weather.as_ref().unwrap().data.is_some());
        assert!(!app.close_weather());
        assert!(!app.stopped);
        app.detections = 8;
        app.handle(message(8, ResearchPhase::Searching), now);
        app.handle(message(7, ResearchPhase::Done), now);
        let panel = app.weather.as_ref().unwrap();
        assert!(panel.visible);
        assert_eq!(panel.request_id, 8);
        assert!(panel.data.is_none());
    }

    #[test]
    fn error_and_missing_values_render_without_zero_or_old_forecast() {
        let mut panel = WeatherPanel {
            request_id: 1,
            visible: true,
            phase: ResearchPhase::Error,
            message: "Não encontrei essa cidade.".into(),
            data: None,
        };
        let mut terminal = Terminal::new(TestBackend::new(80, 24)).unwrap();
        terminal
            .draw(|f| draw(f, &panel, &App::new(&Args::parse_from(["xupon"]))))
            .unwrap();
        assert!(screen_text(&terminal).contains("Não encontrei essa cidade."));
        let mut data = report();
        data.temperature = None;
        data.humidity = None;
        data.daily[0].minimum = None;
        panel.data = Some(data);
        terminal
            .draw(|f| draw(f, &panel, &App::new(&Args::parse_from(["xupon"]))))
            .unwrap();
        let text = screen_text(&terminal);
        assert!(text.contains("Umidade") && text.contains("—"));
        assert!(text.contains("— / 28°"));
        assert!(!text.contains("Não encontrei"));
    }

    fn screen_text(terminal: &Terminal<TestBackend>) -> String {
        let buffer = terminal.backend().buffer();
        buffer
            .content
            .chunks(buffer.area.width as usize)
            .map(|row| row.iter().map(|c| c.symbol()).collect::<String>())
            .collect::<Vec<_>>()
            .join("\n")
    }

    #[test]
    fn overlay_adapts_and_keeps_close_hint_visible() {
        for (width, height) in [
            (120, 38),
            (96, 28),
            (80, 24),
            (48, 22),
            (36, 16),
            (20, 8),
            (1, 1),
        ] {
            let mut app = App::new(&Args::parse_from(["xupon"]));
            app.detections = 1;
            app.handle(message(1, ResearchPhase::Done), Instant::now());
            let mut terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
            terminal
                .draw(|f| {
                    crate::ui::draw(f, &mut app, Instant::now());
                })
                .unwrap();
            let text = screen_text(&terminal);
            if width >= 36 && height >= 16 {
                assert!(text.contains("São Paulo"), "{width}x{height}: {text}");
                assert!(
                    text.contains("Esc") && text.contains("fechar"),
                    "{width}x{height}: {text}"
                );
                assert!(text.contains("Open-Meteo"));
                assert!(text.contains("PREVISÃO"));
            }
            if width == 120 {
                assert!(text.contains("CONDIÇÕES AGORA"));
                assert!(text.contains("POR HORA"));
                assert!(text.contains("Nascer do sol"));
            }
            // Exportação opcional do buffer real para inspecionar cores e recortes.
            if let Ok(path) = std::env::var("XUPON_WEATHER_PREVIEW") {
                let cells: Vec<_> = terminal.backend().buffer().content.iter().map(|c|
                        serde_json::json!({"text": c.symbol(), "fg": format!("{:?}", c.fg), "bg": format!("{:?}", c.bg)})).collect();
                std::fs::write(
                    format!("{path}-{width}x{height}.json"),
                    serde_json::to_string(
                        &serde_json::json!({"width":width,"height":height,"cells":cells}),
                    )
                    .unwrap(),
                )
                .unwrap();
            }
            app.close_weather();
            terminal
                .draw(|f| {
                    crate::ui::draw(f, &mut app, Instant::now());
                })
                .unwrap();
            assert!(!screen_text(&terminal).contains("reabrir"));
        }
    }

    #[test]
    fn weather_events_decode_real_shape_and_keep_null_values() {
        let wire = serde_json::json!({"event":"weather", "id":3, "phase":"done",
            "data":serde_json::from_str::<serde_json::Value>(include_str!("../tests/fixtures/weather.json")).unwrap()});
        let WorkerEvent::Weather {
            id,
            data: Some(data),
            ..
        } = serde_json::from_value(wire).unwrap()
        else {
            panic!("weather event")
        };
        assert_eq!(id, 3);
        assert_eq!(data.temperature, Some(24.2));
        assert_eq!(data.hourly.len(), 24);
        assert!(matches!(
            serde_json::from_str::<WorkerEvent>(
                r#"{"event":"weather","id":3,"phase":"searching"}"#
            )
            .unwrap(),
            WorkerEvent::Weather { data: None, .. }
        ));
    }
}
