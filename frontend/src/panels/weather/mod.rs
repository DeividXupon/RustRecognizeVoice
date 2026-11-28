//! Represent normalized forecast data and adapt the weather view to the terminal width.

mod conditions;
use conditions::{hero, metrics};
mod forecast;
use forecast::{compact, days, hours, sun};
mod format;
use crate::ui::{AMBER, MUTED, TEXT, line_at};
use crate::worker::ResearchPhase;
use format::{big_temperature, date, symbol, time, value, weather_icon, weekday};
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

/// Hourly forecast measurements and daylight state for one local time.
#[derive(Debug, Deserialize)]
pub struct WeatherHour {
    pub time: String,
    pub temperature: Option<f64>,
    pub probability: Option<f64>,
    pub condition: String,
    pub code: Option<u16>,
    pub is_day: bool,
}

/// Daily extremes, precipitation and sun times for one date.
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

/// Units reported alongside normalized weather values.
#[derive(Debug, Default, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum WeatherUnits {
    #[default]
    Metric,
    Imperial,
}

impl WeatherUnits {
    /// Return the temperature suffix appropriate to this report.
    fn temperature(&self) -> &'static str {
        match self {
            Self::Metric => "°C",
            Self::Imperial => "°F",
        }
    }

    /// Return the wind-speed suffix appropriate to this report.
    fn wind(&self) -> &'static str {
        match self {
            Self::Metric => " km/h",
            Self::Imperial => " mph",
        }
    }
}

/// Normalized current conditions and forecasts for the selected place and date.
#[derive(Debug, Deserialize)]
pub struct WeatherReport {
    #[serde(default)]
    pub units: WeatherUnits,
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

/// The active weather request's state, message and optional forecast.
pub struct WeatherPanel {
    pub request_id: u64,
    pub visible: bool,
    pub phase: ResearchPhase,
    pub message: String,
    pub data: Option<WeatherReport>,
}

/// Choose a weather layout that fits the available viewport.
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
            Span::styled(
                crate::tr!("WEATHER", "TEMPO"),
                ratatui::style::Style::new().fg(TEXT).bold(),
            ),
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
            Line::from(crate::trf!(
                "Updated at {}  ",
                "Atualizado às {}  ",
                time(&data.updated_at)
            ))
            .fg(MUTED)
            .right_aligned(),
            heading,
            0,
        );
    }
    let mut keys = vec![
        Span::styled(" Esc ", ratatui::style::Style::new().bg(CARD).fg(TEXT)),
        Span::raw(crate::tr!(" close", " fechar")),
    ];
    if footer.width >= 40 {
        keys.extend([
            Span::raw("   "),
            Span::styled(" W ", ratatui::style::Style::new().bg(CARD).fg(TEXT)),
            Span::raw(crate::tr!(" reopen", " reabrir")),
        ]);
    }
    if footer.width >= 62 {
        keys.extend([
            Span::raw("   "),
            Span::styled(
                crate::tr!(" Space ", " Espaço "),
                ratatui::style::Style::new().bg(CARD).fg(TEXT),
            ),
            Span::raw(crate::tr!(" stop voice", " parar voz")),
        ]);
    }
    line_at(frame, Line::from(keys).fg(MUTED), footer, 0);
    if footer.width >= 94 {
        line_at(
            frame,
            Line::from(crate::tr!("LOCAL FORECAST", "PREVISÃO LOCAL"))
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
                    crate::tr!("Forecast unavailable", "Consulta indisponível")
                } else {
                    crate::tr!("Fetching forecast", "Buscando a previsão")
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

/// Paint the weather panel background and return its content area.
fn surface(frame: &mut Frame, area: Rect, color: Color) -> Rect {
    frame.render_widget(Block::new().bg(color).fg(TEXT), area);
    area.inner(Margin::new(
        2.min(area.width / 4),
        u16::from(area.height >= 4),
    ))
}

/// Place current, hourly and daily details together on large terminals.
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

/// Reflow forecast sections for intermediate terminal widths.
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

/// Prioritize current conditions and compact forecast values in constrained space.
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
        crate::trf!(
            "Feels like {} · Humidity {}",
            "Sensação {} · Umidade {}",
            value(data.apparent_temperature, "°"),
            value(data.humidity, "%")
        ),
        crate::trf!(
            "Wind {} · UV {}",
            "Vento {} · UV {}",
            value(data.wind_speed, data.units.wind()),
            value(data.uv_index, "")
        ),
        crate::trf!(
            "Rain this hour {}",
            "Chuva nesta hora {}",
            value(data.probability, "%")
        ),
    ]
    .into_iter()
    .enumerate()
    {
        line_at(frame, Line::from(text).fg(MUTED), details, y as u16);
    }
    days(frame, data, forecast);
}

#[cfg(test)]
mod tests;
