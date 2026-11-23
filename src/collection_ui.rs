use crate::{
    app::App,
    collection::{Collection, HitMap, TARGET},
    ui::*,
};
use ratatui::{
    Frame,
    layout::{Constraint, Layout, Margin, Rect},
    style::{Color, Style, Stylize},
    text::Line,
    widgets::{Block, BorderType, Borders, Gauge, Paragraph, Wrap},
};
use std::time::Instant;

pub fn draw(frame: &mut Frame, app: &App, now: Instant) -> HitMap {
    let c = app.collection.as_ref().expect("modo coleta");
    let area = frame.area();
    frame.render_widget(Block::new().bg(BACKGROUND).fg(TEXT), area);
    let hits = HitMap::default();
    if area.width < 60 || area.height < 22 {
        frame.render_widget(
            Paragraph::new(format!(
                "COLETA XUPON · {}/200\nAmplie o terminal para 60 × 22.\nEspaço grava/para · Q sai",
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
        "INDISPONÍVEL"
    } else if !c.ready {
        "○ ABRINDO COLEÇÃO"
    } else if c.recording() {
        "● GRAVANDO"
    } else if c.playing.is_some() {
        "▶ REPRODUZINDO"
    } else {
        "○ PARADO"
    };
    let [brand, badge] =
        Layout::horizontal([Constraint::Min(20), Constraint::Length(20)]).areas(header);
    line_at(
        frame,
        Line::from(format!("◉ {} · COLETA DE VOZ", app.word))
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
        .label(format!("{} / {TARGET} amostras salvas", c.samples.len()));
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
        let inner = panel(frame, session, "SUA PRÓXIMA AMOSTRA", CYAN);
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
            "Clique para parar e salvar"
        } else if c.samples.len() >= TARGET {
            "Meta de coleta concluída!"
        } else {
            "Uma fala por gravação"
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
            "Aguarde…"
        } else if c.recording() {
            "ESQ · Parar e salvar"
        } else {
            "ESQ · Gravar"
        },
        if c.recording() { RED } else { CYAN },
        c.can_record(),
    );
    button(
        frame,
        buttons[1],
        "DIR · Apagar última",
        RED,
        c.can_delete(),
    );
    button(
        frame,
        buttons[2],
        if c.playing.is_some() && c.playing.as_deref() == c.samples.last().map(|s| s.name.as_str())
        {
            "MEIO · Parar áudio"
        } else {
            "MEIO · Ouvir última"
        },
        GREEN,
        c.can_play(),
    );
    button(frame, buttons[3], "L · Ver lista", CYAN, c.ready);
    let title = if app.error || c.notice_error {
        "ATENÇÃO"
    } else if c.can_delete() {
        "ÚLTIMA AMOSTRA PODE SER APAGADA"
    } else {
        "EXCLUSÃO LIBERADA APÓS NOVA GRAVAÇÃO"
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
        Line::from("Esq em qualquer ponto: grava/para · Dir apaga · Meio ouve").fg(MUTED),
        footer,
        0,
    );
    line_at(
        frame,
        Line::from(if compact {
            "L lista · Espaço grava · P ouve · Q sai"
        } else {
            "L lista · Espaço grava · P ouve · Backspace apaga · Q sai"
        })
        .fg(MUTED),
        footer,
        1,
    );
    hits
}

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

fn draw_list(frame: &mut Frame, app: &App, area: Rect) -> HitMap {
    let c: &Collection = app.collection.as_ref().expect("modo coleta");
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
        Line::from(format!("GRAVAÇÕES · {} / {TARGET}", c.samples.len()))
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
    let inner = panel(frame, list, "Nº    TEMPO    ARQUIVO", CYAN);
    let visible = usize::from(inner.height);
    let start = c
        .selected
        .saturating_sub(visible / 2)
        .min(c.samples.len().saturating_sub(visible));
    if c.samples.is_empty() {
        line_at(
            frame,
            Line::from("Ainda não há gravações. Volte e clique em Gravar.").fg(MUTED),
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
    let [play, back] = Layout::horizontal([Constraint::Percentage(60), Constraint::Percentage(40)])
        .spacing(1)
        .areas(controls);
    hits.play_selected = play;
    hits.close_list = back;
    let selected_playing = c.playing.is_some()
        && c.playing.as_deref() == c.samples.get(c.selected).map(|s| s.name.as_str());
    button(
        frame,
        play,
        if selected_playing {
            "Enter · Parar reprodução"
        } else {
            "Enter · Ouvir selecionado"
        },
        GREEN,
        c.can_play(),
    );
    button(frame, back, "Esc · Voltar", CYAN, true);
    line_at(
        frame,
        Line::from(app.detail.as_str()).fg(if c.notice_error { RED } else { MUTED }),
        detail,
        0,
    );
    line_at(
        frame,
        Line::from("↑/↓ ou roda: selecionar · Enter: ouvir · L/Esc: voltar").fg(MUTED),
        footer,
        0,
    );
    line_at(
        frame,
        Line::from("Dir apaga a ÚLTIMA · Meio ouve a ÚLTIMA · Q sai").fg(MUTED),
        footer,
        1,
    );
    hits
}
