//! Render a scrollable recording list while keeping the selected entry visible.

use super::button;
use crate::{
    app::App,
    collection::{Collection, HitMap, TARGET},
    ui::*,
};
use ratatui::{
    Frame,
    layout::{Constraint, Layout, Rect},
    style::{Color, Stylize},
    text::Line,
    widgets::Paragraph,
};

/// Render saved recordings and associate visible rows with dataset indices for clicks.
pub(super) fn draw_list(frame: &mut Frame, app: &App, area: Rect) -> HitMap {
    let c: &Collection = app
        .collection
        .as_ref()
        .expect(crate::tr!("collection mode", "modo coleta"));
    let mut hits = HitMap::default();
    let [header, directory, list, controls, detail, footer] = Layout::vertical([
        Constraint::Length(2),
        Constraint::Length(2),
        Constraint::Min(4),
        Constraint::Length(3),
        Constraint::Length(2),
        Constraint::Length(2),
    ])
    .areas(area);
    line_at(
        frame,
        Line::from(crate::trf!(
            "RECORDINGS · {} / {TARGET}",
            "GRAVAÇÕES · {} / {TARGET}",
            c.samples.len()
        ))
        .fg(CYAN)
        .bold(),
        header,
        0,
    );
    line_at(
        frame,
        Line::from(c.directory.as_str()).fg(MUTED),
        directory,
        0,
    );
    let inner = panel(
        frame,
        list,
        crate::tr!("NO.   TIME     FILE", "Nº    TEMPO    ARQUIVO"),
        CYAN,
    );
    let visible = usize::from(inner.height);
    let start = c
        .selected
        .saturating_sub(visible / 2)
        .min(c.samples.len().saturating_sub(visible));
    if c.samples.is_empty() {
        line_at(
            frame,
            Line::from(crate::tr!(
                "No recordings yet. Go back and select Record.",
                "Ainda não há gravações. Volte e clique em Gravar."
            ))
            .fg(MUTED),
            inner,
            0,
        );
    }
    for (row, sample) in c.samples.iter().enumerate().skip(start).take(visible) {
        let rect = Rect::new(inner.x, inner.y + (row - start) as u16, inner.width, 1);
        hits.rows.push((rect, row));
        let selected = row == c.selected;
        let marker = if c.playing.as_deref() == Some(&sample.name) {
            "▶"
        } else if selected {
            "›"
        } else {
            " "
        };
        frame.render_widget(
            Paragraph::new(format!(
                "{marker} {:03}  {:4.1}s  {}",
                row + 1,
                sample.duration,
                sample.name
            ))
            .fg(if selected { TEXT } else { MUTED })
            .bg(if selected {
                Color::Rgb(54, 54, 54)
            } else {
                PANEL
            }),
            rect,
        );
    }
    let [play, delete, back] = Layout::horizontal([
        Constraint::Percentage(40),
        Constraint::Percentage(38),
        Constraint::Percentage(22),
    ])
    .spacing(1)
    .areas(controls);
    hits.play_selected = play;
    hits.delete_selected = delete;
    hits.close_list = back;
    let selected_playing = c.playing.is_some()
        && c.playing.as_deref() == c.samples.get(c.selected).map(|s| s.name.as_str());
    button(
        frame,
        play,
        if selected_playing {
            crate::tr!("Enter · Stop", "Enter · Parar")
        } else {
            crate::tr!("Enter · Play", "Enter · Ouvir")
        },
        GREEN,
        c.can_play(),
    );
    button(
        frame,
        delete,
        crate::tr!("Del · Delete", "Del · Apagar"),
        RED,
        c.can_play(),
    );
    button(
        frame,
        back,
        crate::tr!("Esc · Back", "Esc · Voltar"),
        CYAN,
        true,
    );
    line_at(
        frame,
        Line::from(app.detail.as_str()).fg(if c.notice_error { RED } else { MUTED }),
        detail,
        0,
    );
    line_at(
        frame,
        Line::from(crate::tr!(
            "↑/↓ select · Del/Backspace delete selected",
            "↑/↓ seleciona · Del/Backspace apaga selecionado"
        ))
        .fg(MUTED),
        footer,
        0,
    );
    line_at(
        frame,
        Line::from(crate::tr!(
            "Right deletes LATEST · Middle plays LATEST · Q quits",
            "Dir apaga a ÚLTIMA · Meio ouve a ÚLTIMA · Q sai"
        ))
        .fg(MUTED),
        footer,
        1,
    );
    hits
}
