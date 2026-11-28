//! List events and holidays for the selected calendar date.

use super::GREEN;
use super::{
    Block, CARD, CORAL, CalendarPanel, CalendarReport, Constraint, Date, EVENT, Frame, HOLIDAY,
    Layout, Line, MUTED, Margin, PANEL, Paragraph, Rect, Span, Style, TEXT, Wrap, line_at, months,
    weekdays,
};
use ratatui::style::Stylize;

/// Render selected-day entries and ownership details alongside the month grid.
pub(super) fn agenda_panel(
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
            weekdays()[selected.weekday() as usize],
            selected.day,
            selected.month
        )
    } else {
        format!(
            "{}, {}",
            weekdays()[selected.weekday() as usize],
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
            Line::from(crate::trf!(
                "{} {}",
                "{} de {}",
                months()[selected.month as usize - 1],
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
            lines.push(
                Line::from(crate::tr!("HOLIDAY · ALL DAY", "FERIADO · DIA INTEIRO")).fg(HOLIDAY),
            );
            lines.push(Line::from(holiday.name.clone()).bold());
            lines.push(Line::from(""));
        }
    }
    for event in data.events.iter().filter(|e| e.date == data.selected_date) {
        let time = if event.time.is_empty() {
            crate::tr!("All day", "Dia inteiro")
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
            lines.push(Line::from(crate::trf!("{time}  ·  EVENT", "{time}  ·  EVENTO")).fg(color));
            lines.push(Line::from(event.title.clone()).fg(TEXT).bold());
        }
        if !event.description.is_empty() {
            lines.push(Line::from(event.description.clone()).fg(MUTED));
        }
        if !event.author_name.is_empty() {
            lines.push(Line::from(crate::trf!("By {}", "Por {}", event.author_name)).fg(MUTED));
        }
        if !compact {
            lines.push(Line::from(""));
        }
    }
    if lines.is_empty() {
        lines.push(
            Line::from(crate::tr!(
                "No events on this day.",
                "Nenhum evento neste dia."
            ))
            .fg(MUTED),
        );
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
    // Use the timezone recorded with the event and show it in the header when space permits.
    if !compact && heading.width >= 40 {
        line_at(
            frame,
            Line::from(data.timezone.clone()).fg(MUTED).right_aligned(),
            heading,
            2,
        );
    }
}
