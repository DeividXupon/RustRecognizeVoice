use crate::ui::{GREEN, MUTED, TEXT, line_at};
use crate::worker::ResearchPhase;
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
const MONTHS: [&str; 12] = [
    "Janeiro",
    "Fevereiro",
    "Março",
    "Abril",
    "Maio",
    "Junho",
    "Julho",
    "Agosto",
    "Setembro",
    "Outubro",
    "Novembro",
    "Dezembro",
];
const WEEKDAYS: [&str; 7] = [
    "Domingo",
    "Segunda-feira",
    "Terça-feira",
    "Quarta-feira",
    "Quinta-feira",
    "Sexta-feira",
    "Sábado",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Date {
    pub year: i32,
    pub month: u32,
    pub day: u32,
}
impl Date {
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
    pub fn iso(self) -> String {
        format!("{:04}-{:02}-{:02}", self.year, self.month, self.day)
    }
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
    pub fn weekday(self) -> u32 {
        let offsets = [0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4];
        let y = self.year - i32::from(self.month < 3);
        (y + y / 4 - y / 100 + y / 400 + offsets[self.month as usize - 1] + self.day as i32)
            .rem_euclid(7) as u32
    }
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
#[derive(Debug, Deserialize)]
pub struct Holiday {
    pub date: String,
    pub name: String,
}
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
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Origin {
    Voice(u64),
    View(u64),
}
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
    pub fn loading(origin: Origin, now: Instant) -> Self {
        Self {
            origin,
            visible: true,
            phase: ResearchPhase::Searching,
            message: "Abrindo o calendário…".into(),
            data: None,
            focused_at: now,
            scroll: 0,
        }
    }
}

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
            Span::styled("  CALENDÁRIO", Style::new().fg(CORAL).bold()),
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
        " Esc fechar   ← ↑ ↓ → dia   [ / ] mês   PgUp/PgDn texto   T hoje   C reabrir"
    } else if footer.width >= 56 {
        " Esc fechar   ←→ dia   [ ] mês   PgUp/Dn texto   T hoje"
    } else {
        " Esc fechar   ←→ dia   [ ] mês"
    };
    line_at(frame, Line::from(keys).fg(MUTED), footer, 0);
    let Some(data) = &panel.data else {
        let title = if panel.phase == ResearchPhase::Error {
            "Não foi possível abrir o calendário"
        } else {
            "Preparando seu calendário"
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

fn selection_color(focused: Instant, now: Instant) -> Color {
    let elapsed = now.saturating_duration_since(focused).as_secs_f32();
    // Dois pulsos lentos; o número nunca desaparece e o destaque final permanece.
    let pulse = if elapsed < 3.2 {
        (1.0 - (elapsed * std::f32::consts::TAU / 1.6).cos()) / 2.0
    } else {
        0.0
    };
    Color::Rgb(
        (52.0 + 12.0 * pulse) as u8,
        (34.0 + 6.0 * pulse) as u8,
        (34.0 + 6.0 * pulse) as u8,
    )
}

fn month_grid(
    frame: &mut Frame,
    data: &CalendarReport,
    selected: Date,
    focused: Instant,
    now: Instant,
    area: Rect,
) {
    frame.render_widget(Block::new().bg(PANEL).fg(TEXT), area);
    let inner = area.inner(Margin::new(
        u16::from(area.width >= 35) * 2,
        u16::from(area.height >= 15),
    ));
    let title = Line::from(vec![
        Span::styled(
            MONTHS[selected.month as usize - 1],
            Style::new().fg(CORAL).bold(),
        ),
        Span::styled(format!("  {}", selected.year), Style::new().fg(TEXT)),
    ]);
    line_at(frame, title, inner, 0);
    let legend_height = u16::from(inner.height >= 15);
    let [heading, grid, legend] = Layout::vertical([
        Constraint::Length(2),
        Constraint::Min(0),
        Constraint::Length(legend_height),
    ])
    .areas(inner);
    let columns = Layout::horizontal([Constraint::Ratio(1, 7); 7]).split(heading);
    for (i, weekday) in ["DOM", "SEG", "TER", "QUA", "QUI", "SEX", "SÁB"]
        .iter()
        .enumerate()
    {
        line_at(
            frame,
            Line::from(*weekday)
                .fg(if i == 0 || i == 6 { CORAL } else { MUTED })
                .centered(),
            columns[i],
            1,
        );
    }
    let first = Date { day: 1, ..selected };
    let weeks = (first.weekday() + selected.days()).div_ceil(7);
    let rows = Layout::vertical(vec![Constraint::Ratio(1, weeks); weeks as usize]).split(grid);
    for day in 1..=selected.days() {
        let date = Date { day, ..selected };
        let date_text = date.iso();
        let index = first.weekday() + day - 1;
        let columns =
            Layout::horizontal([Constraint::Ratio(1, 7); 7]).split(rows[(index / 7) as usize]);
        let cell = columns[(index % 7) as usize];
        if cell.height == 0 {
            continue;
        }
        let is_selected = day == selected.day;
        let is_today = date_text == data.today;
        if is_selected {
            frame.render_widget(Block::new().bg(selection_color(focused, now)), cell);
        }
        let number = Span::styled(
            format!(" {day:2} "),
            if is_today {
                Style::new().bg(CORAL).fg(BACKGROUND).bold()
            } else {
                Style::new()
                    .fg(if is_selected {
                        CORAL
                    } else if index.is_multiple_of(7) || index % 7 == 6 {
                        MUTED
                    } else {
                        TEXT
                    })
                    .bold()
            },
        );
        line_at(frame, Line::from(number).centered(), cell, 0);
        let event = data.events.iter().find(|e| e.date == date_text);
        let holiday = data.holidays.iter().find(|h| h.date == date_text);
        if cell.height >= 2 {
            let mut dots = vec![];
            if event.is_some() {
                dots.push(Span::styled("●", Style::new().fg(EVENT)));
            }
            if holiday.is_some() {
                dots.push(Span::styled(" ●", Style::new().fg(HOLIDAY)));
            }
            line_at(frame, Line::from(dots).centered(), cell, 1);
        }
        if cell.height >= 4 && cell.width >= 8 {
            let text = holiday
                .map(|h| h.name.as_str())
                .or_else(|| event.map(|e| e.title.as_str()));
            if let Some(text) = text {
                let max = cell.width.saturating_sub(2) as usize;
                let truncated = if text.chars().count() > max {
                    format!(
                        "{}…",
                        text.chars().take(max.saturating_sub(1)).collect::<String>()
                    )
                } else {
                    text.to_string()
                };
                line_at(frame, Line::from(truncated).fg(MUTED).centered(), cell, 2);
            }
        }
    }
    line_at(
        frame,
        Line::from(vec![
            Span::styled("● Eventos  ", Style::new().fg(EVENT)),
            Span::styled("● Feriados", Style::new().fg(HOLIDAY)),
        ]),
        legend,
        0,
    );
}

fn agenda_panel(
    frame: &mut Frame,
    panel: &CalendarPanel,
    data: &CalendarReport,
    selected: Date,
    area: Rect,
    compact: bool,
) {
    frame.render_widget(
        Block::new().bg(if compact { CARD } else { PANEL }).fg(TEXT),
        area,
    );
    let inner = area.inner(Margin::new(
        u16::from(area.width >= 35) * 2,
        u16::from(!compact && area.height >= 10),
    ));
    let title = if compact {
        format!(
            "{} · {:02}/{:02}",
            WEEKDAYS[selected.weekday() as usize],
            selected.day,
            selected.month
        )
    } else {
        format!(
            "{}, {}",
            WEEKDAYS[selected.weekday() as usize],
            selected.day
        )
    };
    let header_height = if compact { 1 } else { 3 };
    let warning_height = if data.warning.is_empty() {
        0
    } else {
        u16::from(inner.height >= 6) + 1
    };
    let source_height = u16::from(!compact && inner.height >= 15);
    let [heading, entries, warning, source] = Layout::vertical([
        Constraint::Length(header_height),
        Constraint::Min(0),
        Constraint::Length(warning_height),
        Constraint::Length(source_height),
    ])
    .areas(inner);
    line_at(frame, Line::from(title).fg(CORAL).bold(), heading, 0);
    if !compact {
        line_at(
            frame,
            Line::from(format!(
                "{} de {}",
                MONTHS[selected.month as usize - 1],
                selected.year
            ))
            .fg(MUTED),
            heading,
            1,
        );
    }
    let mut lines = Vec::new();
    for holiday in data
        .holidays
        .iter()
        .filter(|h| h.date == data.selected_date)
    {
        if compact {
            lines.push(Line::from(vec![
                Span::styled("● ", Style::new().fg(HOLIDAY)),
                Span::styled(holiday.name.clone(), Style::new().fg(HOLIDAY)),
            ]));
        } else {
            lines.push(Line::from("FERIADO · DIA INTEIRO").fg(HOLIDAY));
            lines.push(Line::from(holiday.name.clone()).bold());
            lines.push(Line::from(""));
        }
    }
    for event in data.events.iter().filter(|e| e.date == data.selected_date) {
        let time = if event.time.is_empty() {
            "Dia inteiro"
        } else {
            event.time.as_str()
        };
        let color = if event.id == data.event_id && data.created {
            GREEN
        } else {
            EVENT
        };
        if compact {
            let prefix = if event.time.is_empty() {
                "● ".into()
            } else {
                format!("{} ", event.time)
            };
            lines.push(Line::from(vec![
                Span::styled(prefix, Style::new().fg(color)),
                Span::raw(event.title.clone()),
            ]));
        } else {
            lines.push(Line::from(format!("{time}  ·  EVENTO")).fg(color));
            lines.push(Line::from(event.title.clone()).fg(TEXT).bold());
        }
        if !event.description.is_empty() {
            lines.push(Line::from(event.description.clone()).fg(MUTED));
        }
        if !event.author_name.is_empty() {
            lines.push(Line::from(format!("Por {}", event.author_name)).fg(MUTED));
        }
        if !compact {
            lines.push(Line::from(""));
        }
    }
    if lines.is_empty() {
        lines.push(Line::from("Nenhum evento neste dia.").fg(MUTED));
    }
    let paragraph = Paragraph::new(lines).wrap(Wrap { trim: true });
    let max_scroll = paragraph
        .line_count(entries.width)
        .saturating_sub(entries.height as usize)
        .min(u16::MAX as usize) as u16;
    frame.render_widget(paragraph.scroll((panel.scroll.min(max_scroll), 0)), entries);
    frame.render_widget(
        Paragraph::new(data.warning.clone())
            .fg(HOLIDAY)
            .wrap(Wrap { trim: true }),
        warning,
    );
    line_at(
        frame,
        Line::from(data.holiday_source.clone()).fg(MUTED),
        source,
        0,
    );
    // Fuso registrado junto ao evento e disponível no cabeçalho quando há espaço.
    if !compact && heading.width >= 40 {
        line_at(
            frame,
            Line::from(data.timezone.clone()).fg(MUTED).right_aligned(),
            heading,
            2,
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{
        app::App,
        cli::Args,
        worker::{WorkerCommand, WorkerEvent},
    };
    use clap::Parser;
    use ratatui::{Terminal, backend::TestBackend, crossterm::event::KeyCode};
    use std::time::Duration;
    fn report() -> CalendarReport {
        serde_json::from_str(include_str!("../tests/fixtures/calendar.json")).unwrap()
    }
    fn event(id: u64, phase: ResearchPhase) -> WorkerEvent {
        WorkerEvent::Calendar {
            id,
            phase,
            message: "Evento salvo".into(),
            data: (phase == ResearchPhase::Done).then(report),
        }
    }
    fn text(terminal: &Terminal<TestBackend>) -> String {
        let buf = terminal.backend().buffer();
        buf.content
            .chunks(buf.area.width as usize)
            .map(|r| r.iter().map(|c| c.symbol()).collect::<String>())
            .collect::<Vec<_>>()
            .join("\n")
    }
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
    #[test]
    fn dismiss_and_navigation_ignore_old_results_and_preserve_events() {
        let mut app = App::new(&Args::parse_from(["xupon"]));
        app.detections = 3;
        let now = Instant::now();
        app.handle(event(3, ResearchPhase::Searching), now);
        assert!(app.close_calendar());
        app.handle(event(3, ResearchPhase::Done), now);
        assert!(!app.calendar.as_ref().unwrap().visible);
        assert_eq!(
            app.calendar
                .as_ref()
                .unwrap()
                .data
                .as_ref()
                .unwrap()
                .events
                .len(),
            5
        );
        let cmd = app.open_calendar("2026-12-25".into(), now);
        let WorkerCommand::CalendarView { request, .. } = cmd else {
            panic!()
        };
        app.handle(
            WorkerEvent::CalendarView {
                request,
                phase: ResearchPhase::Done,
                message: String::new(),
                data: Some(report()),
            },
            now,
        );
        app.calendar_key(KeyCode::Right, now);
        assert_eq!(
            app.calendar
                .as_ref()
                .unwrap()
                .data
                .as_ref()
                .unwrap()
                .selected_date,
            "2026-12-26"
        );
        let cmd = app.calendar_key(KeyCode::Char(']'), now).unwrap();
        let WorkerCommand::CalendarView { request: new, date } = cmd else {
            panic!()
        };
        assert_eq!(date, "2027-01-26");
        app.handle(
            WorkerEvent::CalendarView {
                request,
                phase: ResearchPhase::Done,
                message: String::new(),
                data: Some(report()),
            },
            now,
        );
        app.handle(event(3, ResearchPhase::Done), now);
        assert!(app.calendar.as_ref().unwrap().data.is_none());
        assert!(app.calendar.as_ref().unwrap().origin == Origin::View(new));
        assert!(!app.stopped);
    }

    #[test]
    fn bulk_removal_replaces_visible_events_and_keeps_holidays() {
        let now = Instant::now();
        let mut app = App::new(&Args::parse_from(["xupon"]));
        app.detections = 1;
        app.handle(event(1, ResearchPhase::Searching), now);
        app.handle(event(1, ResearchPhase::Done), now);
        let mut terminal = Terminal::new(TestBackend::new(120, 38)).unwrap();
        terminal
            .draw(|f| {
                crate::ui::draw(f, &mut app, now);
            })
            .unwrap();
        assert!(text(&terminal).contains("Almoço em família"));
        app.detections = 2;
        app.handle(event(2, ResearchPhase::Searching), now);
        let mut data = report();
        data.status = "deleted_many".into();
        data.events.clear();
        app.handle(
            WorkerEvent::Calendar {
                id: 2,
                phase: ResearchPhase::Done,
                message: "5 eventos removidos".into(),
                data: Some(data),
            },
            now,
        );
        app.handle(event(1, ResearchPhase::Done), now);
        terminal
            .draw(|f| {
                crate::ui::draw(f, &mut app, now);
            })
            .unwrap();
        let screen = text(&terminal);
        assert!(!screen.contains("Almoço em família"));
        assert!(screen.contains("5 eventos removidos"));
        assert!(screen.contains("Natal"));
        assert!(
            app.calendar
                .as_ref()
                .unwrap()
                .data
                .as_ref()
                .unwrap()
                .events
                .is_empty()
        );
    }
    #[test]
    fn pulse_finishes_without_hiding_day_or_restarting() {
        let now = Instant::now();
        assert_eq!(
            selection_color(now, now),
            selection_color(now, now + Duration::from_secs(4))
        );
        assert_ne!(
            selection_color(now, now),
            selection_color(now, now + Duration::from_millis(800))
        );
        assert_eq!(
            selection_color(now, now + Duration::from_secs(4)),
            selection_color(now, now + Duration::from_secs(40))
        );
    }
    #[test]
    fn holiday_and_event_are_both_visible_in_responsive_calendar() {
        let now = Instant::now();
        for (width, height) in [
            (120, 38),
            (96, 28),
            (80, 24),
            (48, 22),
            (36, 16),
            (20, 8),
            (1, 1),
        ] {
            let panel = CalendarPanel {
                origin: Origin::Voice(1),
                visible: true,
                phase: ResearchPhase::Done,
                message: "Evento salvo".into(),
                data: Some(report()),
                focused_at: now,
                scroll: 0,
            };
            let mut terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
            terminal
                .draw(|f| draw(f, &panel, now, &App::new(&Args::parse_from(["xupon"]))))
                .unwrap();
            let screen = text(&terminal);
            if width >= 36 {
                assert!(screen.contains("Dezembro"), "{width}x{height}: {screen}");
                assert!(screen.contains("2026"));
                assert!(screen.contains("Natal"), "{width}x{height}: {screen}");
                assert!(
                    screen.contains("Almoço em família"),
                    "{width}x{height}: {screen}"
                );
                assert!(screen.contains("Esc fechar"));
            }
            if let Ok(path) = std::env::var("XUPON_CALENDAR_PREVIEW") {
                let cells:Vec<_>=terminal.backend().buffer().content.iter().map(|c|
                    serde_json::json!({"text":c.symbol(),"fg":format!("{:?}",c.fg),"bg":format!("{:?}",c.bg)})).collect();
                std::fs::write(
                    format!("{path}-{width}x{height}.json"),
                    serde_json::to_string(
                        &serde_json::json!({"width":width,"height":height,"cells":cells}),
                    )
                    .unwrap(),
                )
                .unwrap();
            }
        }
    }
    #[test]
    fn details_scroll_reaches_long_notes_and_unknown_holidays_remain_explicit() {
        let now = Instant::now();
        let mut data = report();
        data.events[2].description = "Uma anotação longa. ".repeat(100) + "Fim da anotação.";
        data.warning = "Feriados indisponíveis agora.".into();
        let mut panel = CalendarPanel {
            origin: Origin::Voice(1),
            visible: true,
            phase: ResearchPhase::Done,
            message: String::new(),
            data: Some(data),
            focused_at: now,
            scroll: 0,
        };
        let mut terminal = Terminal::new(TestBackend::new(80, 24)).unwrap();
        terminal
            .draw(|f| draw(f, &panel, now, &App::new(&Args::parse_from(["xupon"]))))
            .unwrap();
        assert!(text(&terminal).contains("Feriados indisponíveis"));
        panel.scroll = u16::MAX;
        terminal
            .draw(|f| draw(f, &panel, now, &App::new(&Args::parse_from(["xupon"]))))
            .unwrap();
        assert!(text(&terminal).contains("Fim da anotação."));
    }
}
