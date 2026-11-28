//! Render microphone, playback and activation feedback from live worker measurements.

use super::*;

/// Fit live audio feedback into the spare row of an overlay header.
pub(crate) fn draw_audio_strip(frame: &mut Frame, app: &App, header: Rect) {
    if header.height < 2 || header.width < 4 {
        return;
    }
    let area = Rect::new(header.x + 1, header.y + 1, header.width - 2, 1);
    let speaking = app.voice_audio_active();
    let (label, color) = if speaking {
        (
            if app.error_notice_started {
                crate::tr!("System notice", "Aviso do sistema")
            } else {
                crate::tr!("Xupon speaking", "Xupon falando")
            },
            VOICE,
        )
    } else if app.error {
        (crate::tr!("Mic unavailable", "Mic indisponível"), RED)
    } else if app.demo {
        (crate::tr!("Mic · demo", "Mic · demo"), AMBER)
    } else if app.microphone_recovering {
        (crate::tr!("Mic reconnecting", "Mic reconectando"), AMBER)
    } else if app.listening {
        (crate::tr!("Mic active", "Mic ativo"), CYAN)
    } else {
        (crate::tr!("Mic connecting", "Mic conectando"), MUTED)
    };
    let [status, graph, level] = Layout::horizontal([
        Constraint::Length(if area.width >= 36 { 18 } else { 0 }),
        Constraint::Min(1),
        Constraint::Length(if area.width >= 25 { 10 } else { 0 }),
    ])
    .areas(area);
    line_at(frame, Line::from(label).fg(color), status, 0);
    let active = speaking || (app.listening && !app.error && !app.microphone_recovering);
    if active {
        draw_envelope(frame, app, graph);
    } else {
        line_at(
            frame,
            Line::from("─".repeat(graph.width as usize)).fg(BORDER),
            graph,
            0,
        );
    }
    let db = if speaking {
        app.voice_level_db
    } else {
        app.level_db
    };
    line_at(
        frame,
        Line::from(if active {
            format!("{db:.0} dBFS")
        } else {
            "— dBFS".into()
        })
        .fg(color)
        .right_aligned(),
        level,
        0,
    );
}

/// Arrange the detailed input, output and activation meters.
pub(crate) fn draw_audio(frame: &mut Frame, app: &App, area: Rect) {
    let (title, accent) = if app.collection.is_some() {
        (crate::tr!("MICROPHONE", "MICROFONE"), CYAN)
    } else if app.error {
        (crate::tr!("MICROPHONE · ERROR", "MICROFONE · ERRO"), RED)
    } else if app.demo {
        (crate::tr!("MICROPHONE · DEMO", "MICROFONE · DEMO"), AMBER)
    } else if app.microphone_recovering {
        (
            crate::tr!("MICROPHONE · RECONNECTING", "MICROFONE · RECONECTANDO"),
            AMBER,
        )
    } else if app.voice_audio_active() {
        (
            if app.error_notice_started {
                crate::tr!("SYSTEM · NOTICE", "SISTEMA · AVISO")
            } else {
                crate::tr!("XUPON · SPEAKING", "XUPON · FALANDO")
            },
            VOICE,
        )
    } else if app.listening {
        (crate::tr!("MICROPHONE · ACTIVE", "MICROFONE · ATIVO"), CYAN)
    } else {
        (
            crate::tr!("MICROPHONE · CONNECTING", "MICROFONE · CONECTANDO"),
            MUTED,
        )
    };
    let inner = if app.collection.is_some() {
        panel(frame, area, title, accent)
    } else {
        let area = surface(frame, area, AUDIO_BACKGROUND);
        section(frame, area, title, accent)
    };
    let device = if app.microphone_recovering {
        app.microphone_message.as_str()
    } else if app.listening {
        app.device.as_str()
    } else if app.demo {
        crate::tr!(
            "Capture disabled in demo mode",
            "Captura desativada no modo demo"
        )
    } else if app.collection.is_some() {
        crate::tr!(
            "Stopped · left-click anywhere",
            "Parado · esquerdo em qualquer ponto"
        )
    } else {
        crate::tr!("Waiting for audio input", "Aguardando entrada de áudio")
    };
    let device = if app.error {
        crate::tr!("Audio input unavailable", "Entrada de áudio indisponível")
    } else {
        device
    };
    let device = if app.voice_audio_active() && app.listening {
        crate::trf!("Mic active · {device}", "Mic ativo · {device}")
    } else {
        device.to_owned()
    };
    line_at(frame, Line::from(device).fg(TEXT), inner, 0);
    let output_line =
        !app.output_device.is_empty() && inner.height >= 6 && app.collection.is_none();
    if output_line {
        line_at(
            frame,
            Line::from(crate::trf!("Output · {}", "Saída · {}", app.output_device)).fg(MUTED),
            inner,
            1,
        );
    }

    let roomy = app.collection.is_some() && inner.height >= 7;
    let top = if roomy {
        3
    } else if output_line {
        2
    } else {
        1
    };
    if roomy {
        line_at(
            frame,
            Line::from(crate::tr!("RECENT VOLUME", "VOLUME RECENTE")).fg(MUTED),
            inner,
            2,
        );
    }
    let bottom = if roomy { 2 } else { 1 };
    let graph = Rect::new(
        inner.x,
        inner.y + top,
        inner.width,
        inner.height.saturating_sub(top + bottom),
    );
    draw_envelope(frame, app, graph);
    let meter_y = inner.height.saturating_sub(bottom);
    draw_meter(
        frame,
        app,
        Rect::new(inner.x, inner.y + meter_y, inner.width, 1),
    );
    if roomy {
        let [left, right] =
            Layout::horizontal([Constraint::Percentage(50), Constraint::Percentage(50)])
                .areas(Rect::new(inner.x, inner.bottom() - 1, inner.width, 1));
        line_at(
            frame,
            Line::from(crate::tr!("low", "baixo")).fg(MUTED),
            left,
            0,
        );
        line_at(
            frame,
            Line::from(crate::tr!("high", "alto"))
                .fg(MUTED)
                .right_aligned(),
            right,
            0,
        );
    }
}

/// Plot the received RMS history against the available terminal width.
fn draw_envelope(frame: &mut Frame, app: &App, area: Rect) {
    if area.is_empty() {
        return;
    }
    let center = area.y + area.height / 2;
    let buffer = frame.buffer_mut();
    for x in area.x..area.right() {
        buffer[(x, center)].set_symbol("─").set_fg(BORDER);
    }
    let speaking = app.voice_audio_active();
    let history = if speaking {
        &app.voice_level_history
    } else {
        &app.level_history
    };
    let count = history.len().min(usize::from(area.width.div_ceil(2)));
    let start = history.len() - count;
    let offset = area.width.saturating_sub((count as u16).saturating_mul(2));
    let radius = area.height.saturating_sub(1) / 2;
    for (index, level) in history.iter().skip(start).enumerate() {
        let strength = level_ratio(*level);
        if strength < 0.02 {
            continue;
        }
        let x = area.x + offset + index as u16 * 2;
        let half_height = (strength * f32::from(radius)).round() as u16;
        let color = if speaking {
            if index + 5 >= count {
                VOICE
            } else {
                VOICE_HISTORY
            }
        } else if *level > -6.0 {
            AMBER
        } else if index + 5 >= count {
            CYAN
        } else {
            Color::Rgb(48, 124, 137)
        };
        if area.height == 1 {
            let bars = ["▁", "▂", "▃", "▄", "▅", "▆", "▇", "█"];
            buffer[(x, center)]
                .set_symbol(bars[(strength * 7.0).round() as usize])
                .set_fg(color);
            continue;
        }
        for y in center.saturating_sub(half_height)..=(center + half_height).min(area.bottom() - 1)
        {
            buffer[(x, y)].set_symbol("┃").set_fg(color);
        }
    }
}

/// Normalize a bounded decibel level for display.
fn level_ratio(db: f32) -> f32 {
    ((db + 65.0) / 65.0).clamp(0.0, 1.0)
}

/// Fill the available meter width according to its normalized level.
fn draw_meter(frame: &mut Frame, app: &App, area: Rect) {
    let [bar, value] = Layout::horizontal([Constraint::Min(1), Constraint::Length(11)]).areas(area);
    let speaking = app.voice_audio_active();
    let level_db = if speaking {
        app.voice_level_db
    } else {
        app.level_db
    };
    let active = speaking || app.listening;
    let ratio = if active { level_ratio(level_db) } else { 0.0 };
    let lit = (ratio * f32::from(bar.width)).round() as u16;
    let buffer = frame.buffer_mut();
    for i in 0..bar.width {
        let position = f32::from(i + 1) / f32::from(bar.width);
        let color = if i >= lit {
            BORDER
        } else if speaking {
            VOICE
        } else if position > 0.95 {
            RED
        } else if position > 0.8 {
            AMBER
        } else {
            CYAN
        };
        buffer[(bar.x + i, bar.y)].set_symbol("━").set_fg(color);
    }
    let text = if active {
        format!("{level_db:.0} dBFS")
    } else {
        "— dBFS".into()
    };
    line_at(
        frame,
        Line::from(text)
            .fg(if speaking {
                VOICE
            } else if level_db > -6.0 {
                AMBER
            } else {
                TEXT
            })
            .bold()
            .right_aligned(),
        value,
        0,
    );
}

/// Show detector probability, threshold and consecutive-frame progress together.
pub(super) fn draw_activation(
    frame: &mut Frame,
    app: &App,
    now: Instant,
    area: Rect,
    show_title: bool,
) {
    let capturing = app.speech_phase == TranscriptionPhase::Capturing;
    let followup_label = crate::trf!(
        "Continue speaking · {} s",
        "Pode continuar · {} s",
        app.conversation_remaining
    );
    let confirmed = app.confirming(now) || capturing;
    let (label, accent) = if app.error {
        (
            crate::tr!("Detector unavailable", "Detector indisponível"),
            RED,
        )
    } else if capturing {
        (
            crate::tr!("Listening for command", "Ouvindo comando"),
            GREEN,
        )
    } else if app.speech_phase == TranscriptionPhase::Transcribing {
        (crate::tr!("Transcribing…", "Transcrevendo…"), AMBER)
    } else if app.conversation_remaining > 0 {
        (followup_label.as_str(), GREEN)
    } else if confirmed {
        (
            if app.demo {
                crate::tr!("Simulated activation", "Confirmação simulada")
            } else {
                crate::tr!("Wake word detected!", "Palavra detectada!")
            },
            GREEN,
        )
    } else if app.demo {
        (
            crate::tr!("Space to simulate", "Espaço para simular"),
            AMBER,
        )
    } else if app.listening && app.model_loaded {
        (crate::tr!("Waiting", "Aguardando"), CYAN)
    } else if app.listening {
        (crate::tr!("Waiting for model", "Aguardando modelo"), AMBER)
    } else {
        (crate::tr!("Preparing…", "Preparando…"), MUTED)
    };
    let area = surface(frame, area, ACTIVATION_BACKGROUND);
    let inner = if show_title {
        section(frame, area, crate::tr!("ACTIVATION", "ATIVAÇÃO"), accent)
    } else {
        area
    };
    line_at(
        frame,
        Line::from(vec![
            Span::styled("●  ", Style::new().fg(accent)),
            Span::styled(app.word.as_str(), Style::new().fg(TEXT).bold()),
        ]),
        inner,
        0,
    );
    line_at(frame, Line::from(label).fg(accent), inner, 1);
    let score = app.score.map_or_else(|| "—".into(), |s| format!("{s:.6}"));
    let values = format!("{score} / {:.6}", app.threshold());
    let progress = format!(
        " · {}/{}",
        app.confirmation_progress(),
        app.confirm_frames()
    );
    let score_line = if inner.width as usize >= 6 + values.len() + progress.len() {
        format!("Score {values}{progress}")
    } else if inner.width as usize >= values.len() + progress.len() {
        format!("{values}{progress}")
    } else {
        values
    };
    line_at(frame, Line::from(score_line).fg(MUTED), inner, 2);
}
