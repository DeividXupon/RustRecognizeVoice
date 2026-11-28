//! Track local calendar selection and render the latest committed calendar report.

mod agenda;
use agenda::agenda_panel;
mod month;
use crate::ui::{GREEN, MUTED, TEXT, line_at};
use crate::worker::ResearchPhase;
use month::month_grid;
use ratatui::{
    Frame,
    layout::{Constraint, Layout, Margin, Rect},
    style::{Color, Style, Stylize},
    text::{Line, Span},
    widgets::{Block, Clear, Paragraph, Wrap},
};
use serde::Deserialize;
use std::time::Instant;

const BACKGROUND: Color = Color::Rgb(18, 18, 18);
const PANEL: Color = Color::Rgb(27, 27, 27);
const CARD: Color = Color::Rgb(35, 35, 35);
const CORAL: Color = Color::Rgb(232, 137, 132);
const EVENT: Color = Color::Rgb(184, 165, 221);
const HOLIDAY: Color = Color::Rgb(226, 195, 136);
/// Return localized month labels in calendar order.
fn months() -> [&'static str; 12] {
    [
        crate::tr!("January", "Janeiro"),
        crate::tr!("February", "Fevereiro"),
        crate::tr!("March", "Março"),
        crate::tr!("April", "Abril"),
        crate::tr!("May", "Maio"),
        crate::tr!("June", "Junho"),
        crate::tr!("July", "Julho"),
        crate::tr!("August", "Agosto"),
        crate::tr!("September", "Setembro"),
        crate::tr!("October", "Outubro"),
        crate::tr!("November", "Novembro"),
        crate::tr!("December", "Dezembro"),
    ]
}
/// Return localized weekday headings in display order.
fn weekdays() -> [&'static str; 7] {
    [
        crate::tr!("Sunday", "Domingo"),
        crate::tr!("Monday", "Segunda-feira"),
        crate::tr!("Tuesday", "Terça-feira"),
        crate::tr!("Wednesday", "Quarta-feira"),
        crate::tr!("Thursday", "Quinta-feira"),
        crate::tr!("Friday", "Sexta-feira"),
        crate::tr!("Saturday", "Sábado"),
    ]
}

/// A calendar date independent of wall-clock time and time zone.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Date {
    pub year: i32,
    pub month: u32,
    pub day: u32,
}
impl Date {
    /// Accept a valid ISO date or return None for malformed or impossible values.
    pub fn parse(value: &str) -> Option<Self> {
        if value.len() != 10 || value.as_bytes()[4] != b'-' || value.as_bytes()[7] != b'-' {
            return None;
        }
        let result = Self {
            year: value.get(..4)?.parse().ok()?,
            month: value.get(5..7)?.parse().ok()?,
            day: value.get(8..10)?.parse().ok()?,
        };
        (result.year >= 1900
            && result.year <= 2199
            && (1..=12).contains(&result.month)
            && result.day >= 1
            && result.day <= result.days())
        .then_some(result)
    }
    /// Format the selected date for a worker calendar request.
    pub fn iso(self) -> String {
        format!("{:04}-{:02}-{:02}", self.year, self.month, self.day)
    }
    /// Return the number of days in the month, including leap-year behavior.
    pub fn days(self) -> u32 {
        match self.month {
            4 | 6 | 9 | 11 => 30,
            2 => {
                if self.year % 4 == 0 && (self.year % 100 != 0 || self.year % 400 == 0) {
                    29
                } else {
                    28
                }
            }
            _ => 31,
        }
    }
    /// Find the weekday offset used to lay out the month.
    pub fn weekday(self) -> u32 {
        let offsets = [0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4];
        let y = self.year - i32::from(self.month < 3);
        (y + y / 4 - y / 100 + y / 400 + offsets[self.month as usize - 1] + self.day as i32)
            .rem_euclid(7) as u32
    }
    /// Move by whole months and clamp the selected day to the destination month.
    pub fn shift_month(self, offset: i32) -> Option<Self> {
        let absolute = self.year * 12 + self.month as i32 - 1 + offset;
        let mut result = Self {
            year: absolute.div_euclid(12),
            month: (absolute.rem_euclid(12) + 1) as u32,
            day: self.day,
        };
        result.day = result.day.min(result.days());
        (1900..=2199).contains(&result.year).then_some(result)
    }
    /// Move by calendar days across month and year boundaries.
    pub fn shift_day(self, offset: i32) -> Option<Self> {
        let mut result = self;
        for _ in 0..offset.unsigned_abs() {
            if offset > 0 {
                if result.day < result.days() {
                    result.day += 1;
                } else {
                    result = result.shift_month(1)?;
                    result.day = 1;
                }
            } else if result.day > 1 {
                result.day -= 1;
            } else {
                result = result.shift_month(-1)?;
                result.day = result.days();
            }
        }
        Some(result)
    }
}

/// A committed event returned by the worker, including its owner where known.
#[derive(Debug, Deserialize)]
pub struct CalendarEntry {
    pub id: String,
    pub date: String,
    pub time: String,
    pub title: String,
    pub description: String,
    #[serde(default)]
    pub author_name: String,
}
/// A regional holiday associated with an ISO calendar date.
#[derive(Debug, Deserialize)]
pub struct Holiday {
    pub date: String,
    pub name: String,
}
/// The selected date, month inventory and holiday data returned by the worker.
#[derive(Debug, Deserialize)]
pub struct CalendarReport {
    #[serde(default)]
    pub status: String,
    pub selected_date: String,
    pub today: String,
    pub timezone: String,
    pub events: Vec<CalendarEntry>,
    pub holidays: Vec<Holiday>,
    pub holiday_source: String,
    pub warning: String,
    pub created: bool,
    pub event_id: String,
}
/// Identify whether voice or keyboard opened the calendar overlay.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Origin {
    Voice(u64),
    View(u64),
}
/// Hold the selected day, request ownership and the latest report.
pub struct CalendarPanel {
    pub origin: Origin,
    pub visible: bool,
    pub phase: ResearchPhase,
    pub message: String,
    pub data: Option<CalendarReport>,
    pub focused_at: Instant,
    pub scroll: u16,
}
impl CalendarPanel {
    /// Initialize the panel's pending request and its originating view.
    pub fn loading(origin: Origin, now: Instant) -> Self {
        Self {
            origin,
            visible: true,
            phase: ResearchPhase::Searching,
            message: crate::tr!("Opening calendar…", "Abrindo o calendário…").into(),
            data: None,
            focused_at: now,
            scroll: 0,
        }
    }
}

/// Lay out the month and agenda for the current terminal size.
pub fn draw(frame: &mut Frame, panel: &CalendarPanel, now: Instant, app: &crate::app::App) {
    let screen = frame.area();
    frame.render_widget(Clear, screen);
    frame.render_widget(Block::new().bg(Color::Rgb(12, 12, 12)), screen);
    let area = screen.inner(Margin::new(
        u16::from(screen.width >= 42) * 2,
        u16::from(screen.height >= 20),
    ));
    frame.render_widget(Block::new().bg(BACKGROUND).fg(TEXT), area);
    let [header, body, footer] = Layout::vertical([
        Constraint::Length(2),
        Constraint::Min(0),
        Constraint::Length(1),
    ])
    .areas(area);
    line_at(
        frame,
        Line::from(vec![
            Span::styled(
                crate::tr!("  CALENDAR", "  CALENDÁRIO"),
                Style::new().fg(CORAL).bold(),
            ),
            Span::styled("  /  Xupon", Style::new().fg(MUTED)),
        ]),
        header,
        0,
    );
    crate::ui::draw_audio_strip(frame, app, header);
    if header.width >= 70 && !panel.message.is_empty() && panel.phase == ResearchPhase::Done {
        line_at(
            frame,
            Line::from(format!("{}  ", panel.message))
                .fg(
                    if panel
                        .data
                        .as_ref()
                        .is_some_and(|d| matches!(d.status.as_str(), "ambiguous" | "not_found"))
                    {
                        HOLIDAY
                    } else {
                        GREEN
                    },
                )
                .right_aligned(),
            header,
            0,
        );
    }
    let keys = if footer.width >= 90 {
        crate::tr!(
            " Esc close   ← ↑ ↓ → day   [ / ] month   PgUp/PgDn text   T today   C reopen",
            " Esc fechar   ← ↑ ↓ → dia   [ / ] mês   PgUp/PgDn texto   T hoje   C reabrir"
        )
    } else if footer.width >= 56 {
        crate::tr!(
            " Esc close   ←→ day   [ ] month   PgUp/Dn text   T today",
            " Esc fechar   ←→ dia   [ ] mês   PgUp/Dn texto   T hoje"
        )
    } else {
        crate::tr!(
            " Esc close   ←→ day   [ ] month",
            " Esc fechar   ←→ dia   [ ] mês"
        )
    };
    line_at(frame, Line::from(keys).fg(MUTED), footer, 0);
    let Some(data) = &panel.data else {
        let title = if panel.phase == ResearchPhase::Error {
            crate::tr!(
                "Could not open the calendar",
                "Não foi possível abrir o calendário"
            )
        } else {
            crate::tr!("Loading your calendar", "Preparando seu calendário")
        };
        let inner = body.inner(Margin::new(2, u16::from(body.height > 4) * 2));
        frame.render_widget(
            Paragraph::new(vec![
                Line::from(title).fg(CORAL).bold(),
                Line::from(""),
                Line::from(panel.message.clone()).fg(MUTED),
            ])
            .wrap(Wrap { trim: true })
            .centered(),
            inner,
        );
        return;
    };
    let Some(selected) = Date::parse(&data.selected_date) else {
        return;
    };
    let wide = body.width >= 78 && body.height >= 17;
    if wide {
        let [month, agenda] = Layout::horizontal([
            Constraint::Min(0),
            Constraint::Length((body.width * 3 / 10).clamp(28, 36)),
        ])
        .spacing(2)
        .areas(body);
        month_grid(frame, data, selected, panel.focused_at, now, month);
        agenda_panel(frame, panel, data, selected, agenda, false);
    } else {
        let first = Date { day: 1, ..selected };
        let weeks = (first.weekday() + selected.days()).div_ceil(7) as u16;
        let grid_height = (weeks * 2 + 5).min(body.height.saturating_sub(4));
        let [month, agenda] =
            Layout::vertical([Constraint::Length(grid_height), Constraint::Min(0)])
                .spacing(u16::from(body.height >= 23))
                .areas(body);
        month_grid(frame, data, selected, panel.focused_at, now, month);
        agenda_panel(frame, panel, data, selected, agenda, true);
    }
}

#[cfg(test)]
mod tests;
