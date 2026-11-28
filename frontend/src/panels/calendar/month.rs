//! Paint the calendar month grid with selection, today and event indicators.

use super::{
    BACKGROUND, Block, CORAL, CalendarReport, Color, Constraint, Date, EVENT, Frame, HOLIDAY,
    Instant, Layout, Line, MUTED, Margin, PANEL, Rect, Span, Style, TEXT, line_at, months,
};
use ratatui::style::Stylize;

/// Choose the highlight for the selected day in the active view.
pub(super) fn selection_color(focused: Instant, now: Instant) -> Color {
    let elapsed = now.saturating_duration_since(focused).as_secs_f32();
    // Pulse twice slowly while keeping the count visible, then retain the final highlight.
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

/// Lay out weekdays and events using the selected month's actual dates.
pub(super) fn month_grid(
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
            months()[selected.month as usize - 1],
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
    for (i, weekday) in [
        crate::tr!("SUN", "DOM"),
        crate::tr!("MON", "SEG"),
        crate::tr!("TUE", "TER"),
        crate::tr!("WED", "QUA"),
        crate::tr!("THU", "QUI"),
        crate::tr!("FRI", "SEX"),
        crate::tr!("SAT", "SÁB"),
    ]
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
            Span::styled(
                crate::tr!("● Events  ", "● Eventos  "),
                Style::new().fg(EVENT),
            ),
            Span::styled(
                crate::tr!("● Holidays", "● Feriados"),
                Style::new().fg(HOLIDAY),
            ),
        ]),
        legend,
        0,
    );
}
