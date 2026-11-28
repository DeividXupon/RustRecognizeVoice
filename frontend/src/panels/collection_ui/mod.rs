//! Draw live recording controls and return the exact interactive terminal regions.

mod recordings;
use crate::{
    app::App,
    collection::{HitMap, TARGET},
    ui::*,
};
use ratatui::{
    Frame,
    layout::{Constraint, Layout, Margin, Rect},
    style::{Color, Style, Stylize},
    text::Line,
    widgets::{Block, BorderType, Borders, Gauge, Paragraph, Wrap},
};
use recordings::draw_list;
use std::time::Instant;

/// Render recording controls, list visibility and hit regions for the collection state.
pub fn draw(frame: &mut Frame, app: &App, now: Instant) -> HitMap {
    let c = app
        .collection
        .as_ref()
        .expect(crate::tr!("collection mode", "modo coleta"));
    let area = frame.area();
    frame.render_widget(Block::new().bg(BACKGROUND).fg(TEXT), area);
    let hits = HitMap::default();
    if area.width < 60 || area.height < 22 {
        frame.render_widget(
            Paragraph::new(crate::trf!("XUPON SAMPLES · {}/200\nResize the terminal to 60 × 22.\nSpace records/stops · Q quits", "COLETA XUPON · {}/200\nAmplie o terminal para 60 × 22.\nEspaço grava/para · Q sai",
                c.samples.len()
            ))
            .fg(AMBER)
            .wrap(Wrap { trim: true }),
            area,
        );
        return hits;
    }
    let content = area.inner(Margin::new(2, 1));
    if c.show_list {
        return draw_list(frame, app, content);
    }
    let compact = content.width < 72;
    let [header, progress, main, controls, detail, footer] = Layout::vertical([
        Constraint::Length(2),
        Constraint::Length(2),
        Constraint::Min(4),
        Constraint::Length(if compact { 6 } else { 3 }),
        Constraint::Length(3),
        Constraint::Length(2),
    ])
    .areas(content);
    let state = if app.error {
        crate::tr!("UNAVAILABLE", "INDISPONÍVEL")
    } else if !c.ready {
        crate::tr!("○ OPENING COLLECTION", "○ ABRINDO COLEÇÃO")
    } else if c.recording() {
        crate::tr!("● RECORDING", "● GRAVANDO")
    } else if c.playing.is_some() {
        crate::tr!("▶ PLAYING", "▶ REPRODUZINDO")
    } else {
        crate::tr!("○ IDLE", "○ PARADO")
    };
    let [brand, badge] =
        Layout::horizontal([Constraint::Min(20), Constraint::Length(20)]).areas(header);
    line_at(
        frame,
        Line::from(crate::trf!(
            "◉ {} · VOICE COLLECTION",
            "◉ {} · COLETA DE VOZ",
            app.word
        ))
        .fg(TEXT)
        .bold(),
        brand,
        0,
    );
    line_at(
        frame,
        Line::from(state)
            .fg(if c.recording() { RED } else { CYAN })
            .right_aligned(),
        badge,
        0,
    );
    let progress_bar = Gauge::default()
        .gauge_style(
            Style::new()
                .fg(if c.samples.len() >= TARGET {
                    GREEN
                } else {
                    CYAN
                })
                .bg(BORDER),
        )
        .ratio((c.samples.len() as f64 / TARGET as f64).min(1.0))
        .label(crate::trf!(
            "{} / {TARGET} samples saved",
            "{} / {TARGET} amostras salvas",
            c.samples.len()
        ));
    frame.render_widget(
        progress_bar,
        Rect::new(progress.x, progress.y, progress.width, 1),
    );
    if compact {
        draw_audio(frame, app, main);
    } else {
        let [audio, session] =
            Layout::horizontal([Constraint::Percentage(62), Constraint::Percentage(38)])
                .spacing(1)
                .areas(main);
        draw_audio(frame, app, audio);
        let inner = panel(
            frame,
            session,
            crate::tr!("YOUR NEXT SAMPLE", "SUA PRÓXIMA AMOSTRA"),
            CYAN,
        );
        let time = c
            .recording_since
            .map(|start| now.saturating_duration_since(start).as_secs_f32());
        let center = inner.height.saturating_sub(5) / 2;
        line_at(
            frame,
            Line::from(app.word.as_str()).fg(TEXT).bold().centered(),
            inner,
            center,
        );
        line_at(
            frame,
            Line::from(time.map_or_else(
                || format!("{} / {TARGET}", c.samples.len()),
                |time| format!("● {time:.1} / 10 s"),
            ))
            .fg(if c.recording() { RED } else { CYAN })
            .bold()
            .centered(),
            inner,
            center + 2,
        );
        let instruction = if c.recording() {
            crate::tr!("Click to stop and save", "Clique para parar e salvar")
        } else if c.samples.len() >= TARGET {
            crate::tr!("Collection target reached!", "Meta de coleta concluída!")
        } else {
            crate::tr!("One utterance per recording", "Uma fala por gravação")
        };
        line_at(
            frame,
            Line::from(instruction).fg(MUTED).centered(),
            inner,
            center + 4,
        );
    }
    let buttons = if compact {
        let [top, bottom] =
            Layout::vertical([Constraint::Length(3), Constraint::Length(3)]).areas(controls);
        let [a, b] = Layout::horizontal([Constraint::Percentage(50), Constraint::Percentage(50)])
            .spacing(1)
            .areas(top);
        let [d, e] = Layout::horizontal([Constraint::Percentage(50), Constraint::Percentage(50)])
            .spacing(1)
            .areas(bottom);
        [a, b, d, e]
    } else {
        Layout::horizontal([
            Constraint::Percentage(28),
            Constraint::Percentage(26),
            Constraint::Percentage(23),
            Constraint::Percentage(23),
        ])
        .spacing(1)
        .areas(controls)
    };
    button(
        frame,
        buttons[0],
        if c.pending {
            crate::tr!("Please wait…", "Aguarde…")
        } else if c.recording() {
            crate::tr!("LEFT · Stop and save", "ESQ · Parar e salvar")
        } else {
            crate::tr!("LEFT · Record", "ESQ · Gravar")
        },
        if c.recording() { RED } else { CYAN },
        c.can_record(),
    );
    button(
        frame,
        buttons[1],
        crate::tr!("RIGHT · Delete latest", "DIR · Apagar última"),
        RED,
        c.can_delete(),
    );
    button(
        frame,
        buttons[2],
        if c.playing.is_some() && c.playing.as_deref() == c.samples.last().map(|s| s.name.as_str())
        {
            crate::tr!("MIDDLE · Stop audio", "MEIO · Parar áudio")
        } else {
            crate::tr!("MIDDLE · Play latest", "MEIO · Ouvir última")
        },
        GREEN,
        c.can_play(),
    );
    button(
        frame,
        buttons[3],
        crate::tr!("L · Show list", "L · Ver lista"),
        CYAN,
        c.ready,
    );
    let title = if app.error || c.notice_error {
        crate::tr!("NOTICE", "ATENÇÃO")
    } else if c.can_delete() {
        crate::tr!(
            "LATEST SAMPLE CAN BE DELETED",
            "ÚLTIMA AMOSTRA PODE SER APAGADA"
        )
    } else {
        crate::tr!(
            "RECORD ANOTHER SAMPLE TO ENABLE DELETION",
            "EXCLUSÃO LIBERADA APÓS NOVA GRAVAÇÃO"
        )
    };
    let inner = panel(
        frame,
        detail,
        title,
        if app.error || c.notice_error {
            RED
        } else {
            MUTED
        },
    );
    line_at(frame, Line::from(app.detail.as_str()).fg(TEXT), inner, 0);
    line_at(
        frame,
        Line::from(crate::tr!(
            "Left click records/stops · Right deletes · Middle plays",
            "Esq em qualquer ponto: grava/para · Dir apaga · Meio ouve"
        ))
        .fg(MUTED),
        footer,
        0,
    );
    line_at(
        frame,
        Line::from(if compact {
            crate::tr!(
                "L list · Space record · P play · Q quit",
                "L lista · Espaço grava · P ouve · Q sai"
            )
        } else {
            crate::tr!(
                "L list · Space record · P play · Backspace delete · Q quit",
                "L lista · Espaço grava · P ouve · Backspace apaga · Q sai"
            )
        })
        .fg(MUTED),
        footer,
        1,
    );
    hits
}

/// Draw a button with appearance matching whether its action is currently available.
fn button(frame: &mut Frame, area: Rect, label: &str, accent: Color, enabled: bool) {
    let color = if enabled { accent } else { BORDER };
    let block = Block::new()
        .borders(Borders::ALL)
        .border_type(BorderType::Rounded)
        .border_style(Style::new().fg(color))
        .bg(PANEL);
    frame.render_widget(
        Paragraph::new(label)
            .centered()
            .fg(if enabled { accent } else { MUTED })
            .bold()
            .block(block),
        area,
    );
}
