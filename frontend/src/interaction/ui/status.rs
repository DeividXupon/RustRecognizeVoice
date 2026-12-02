//! Render device, speaker, session and keyboard status for the active mode.

use super::*;

/// Format the current worker and conversation statistics within the available width.
pub(super) fn draw_stats(frame: &mut Frame, app: &App, now: Instant, area: Rect) {
    let last_text = app.last_detection.map_or_else(
        || "—".into(),
        |last| {
            let seconds = now.saturating_duration_since(last).as_secs();
            if seconds < 2 {
                crate::tr!("now", "agora").into()
            } else if seconds < 60 {
                crate::trf!("{seconds}s ago", "há {seconds}s")
            } else {
                crate::trf!("{}min ago", "há {}min", seconds / 60)
            }
        },
    );
    let activations = crate::trf!(
        "Activations {} · last {last_text}",
        "Ativações {} · última {last_text}",
        app.detections
    );
    let context = if app.transcription_enabled && !app.demo {
        Some(if app.context_active {
            let minutes = app.context_remaining_seconds.div_ceil(60);
            let questions = if app.context_turns == 1 {
                crate::tr!("question", "pergunta")
            } else {
                crate::tr!("questions", "perguntas")
            };
            let label = if app.context_reset_at.is_some() {
                crate::tr!("New context", "Novo contexto")
            } else {
                crate::tr!("Context", "Contexto")
            };
            format!(
                "{label} · {minutes} min · {} {questions}",
                app.context_turns
            )
        } else if app.context_was_active {
            crate::tr!("Context closed", "Contexto encerrado").into()
        } else {
            crate::tr!("No active conversation", "Sem conversa ativa").into()
        })
    } else {
        None
    };
    let text = if let Some(context) = context {
        if context.chars().count() + activations.chars().count() + 3 <= usize::from(area.width) {
            format!("{context} · {activations}")
        } else {
            context
        }
    } else {
        activations
    };
    let color = if app.context_reset_at.is_some() {
        GREEN
    } else {
        MUTED
    };
    line_at(frame, Line::from(text).fg(color), area, 0);
}

/// Format the latest speaker identification phase and its display label.
pub(super) fn speaker_line(app: &App) -> Line<'static> {
    if !app.transcription_enabled || app.demo {
        return Line::default();
    }
    let (label, color) = match app.speaker_phase {
        SpeakerPhase::Idle => (
            crate::tr!("Speaker · waiting for speech", "Voz · aguardando fala"),
            MUTED,
        ),
        SpeakerPhase::Identifying => (
            crate::tr!("Speaker · identifying…", "Voz · identificando…"),
            AMBER,
        ),
        SpeakerPhase::Known => (crate::tr!("Known speaker", "Voz conhecida"), GREEN),
        SpeakerPhase::Unknown => (crate::tr!("Unknown speaker", "Voz desconhecida"), MUTED),
        SpeakerPhase::Error => (
            crate::tr!("Identification unavailable", "Identificação indisponível"),
            AMBER,
        ),
    };
    let mut spans = vec![Span::styled(label, Style::new().fg(color))];
    if matches!(
        app.speaker_phase,
        SpeakerPhase::Known | SpeakerPhase::Unknown
    ) && !app.speaker_id.is_empty()
    {
        spans.push(Span::styled(
            format!(" · ID: {}", app.speaker_id),
            Style::new().fg(TEXT),
        ));
    }
    if !app.speaker_message.is_empty() {
        spans.push(Span::styled(
            format!(" · {}", app.speaker_message),
            Style::new().fg(MUTED),
        ));
    }
    Line::from(spans)
}

/// Render identification progress for the current utterance.
pub(super) fn draw_speaker(frame: &mut Frame, app: &App, area: Rect) {
    frame.render_widget(
        Paragraph::new(speaker_line(app)).wrap(Wrap { trim: true }),
        area,
    );
}

/// Show the active informational or error message.
pub(super) fn draw_notice(frame: &mut Frame, app: &App, area: Rect) {
    if area.is_empty() {
        return;
    }
    if !app.error && !app.demo && !app.context_message.is_empty() {
        let inner = section(
            frame,
            area,
            crate::tr!("CONVERSATION MEMORY", "MEMÓRIA DA CONVERSA"),
            AMBER,
        );
        frame.render_widget(
            Paragraph::new(app.context_message.as_str())
                .fg(AMBER)
                .wrap(Wrap { trim: true }),
            inner,
        );
        return;
    }
    if !app.error && !app.demo && app.context_reset_at.is_some() {
        let inner = section(
            frame,
            area,
            crate::tr!("CONTEXT RESET", "CONTEXTO REINICIADO"),
            GREEN,
        );
        frame.render_widget(
            Paragraph::new(crate::tr!(
                "New conversation started.",
                "Nova conversa iniciada."
            ))
            .fg(GREEN),
            inner,
        );
        return;
    }
    if !app.error
        && !app.demo
        && let Some(reason) = &app.last_chime_reason
    {
        let inner = section(
            frame,
            area,
            crate::tr!("LAST SOUND NOTIFICATION", "ÚLTIMO AVISO SONORO"),
            AMBER,
        );
        frame.render_widget(Paragraph::new(reason.as_str()).fg(AMBER), inner);
        return;
    }
    let (title, accent) =
        if app.error || (app.text_only && app.speech_phase == TranscriptionPhase::Error) {
            (crate::tr!("NEEDS ATTENTION", "PRECISA DE ATENÇÃO"), RED)
        } else if app.demo {
            (crate::tr!("INTERFACE ONLY", "SOMENTE INTERFACE"), AMBER)
        } else if app.listening && !app.model_loaded {
            (
                crate::tr!(
                    "MICROPHONE ACTIVE · DETECTION PENDING",
                    "MICROFONE ATIVO · DETECÇÃO PENDENTE"
                ),
                AMBER,
            )
        } else if app.listening {
            (crate::tr!("NOTICE", "AVISO"), AMBER)
        } else {
            (crate::tr!("STARTING", "INICIANDO"), MUTED)
        };
    let title = if area.width < 44 && app.listening && !app.model_loaded {
        crate::tr!(
            "MICROPHONE ACTIVE · NO MODEL",
            "MICROFONE ATIVO · SEM MODELO"
        )
    } else {
        title
    };
    let inner = section(frame, area, title, accent);
    frame.render_widget(
        Paragraph::new(app.detail.as_str())
            .fg(if app.error { RED } else { MUTED })
            .wrap(Wrap { trim: true }),
        inner,
    );
}

/// Select and render the keyboard hints applicable to this view.
pub(super) fn draw_footer(frame: &mut Frame, app: &App, area: Rect) {
    if app.composer.focused {
        line_at(
            frame,
            Line::from(crate::tr!("Ctrl+C exit", "Ctrl+C sair")).fg(MUTED),
            area,
            0,
        );
        return;
    }
    let mut keys = vec![
        Span::styled("Q / Esc", Style::new().fg(TEXT)),
        Span::styled(crate::tr!(" exit", " sair"), Style::new().fg(MUTED)),
    ];
    if !app.text_only {
        keys.push(Span::styled("   -/+", Style::new().fg(TEXT)));
        keys.push(Span::styled(
            crate::tr!(" threshold", " exigência"),
            Style::new().fg(MUTED),
        ));
    }
    if !app.dashboard_url.is_empty() {
        keys.insert(
            0,
            Span::styled(format!("{}   ", app.dashboard_url), Style::new().fg(TEXT)),
        );
    }
    if app.weather.is_some() {
        keys.push(Span::styled(
            crate::tr!("   W weather", "   W clima"),
            Style::new().fg(TEXT),
        ));
    }
    if !app.demo && area.width >= 70 {
        keys.push(Span::styled(
            crate::tr!("   C calendar", "   C agenda"),
            Style::new().fg(TEXT),
        ));
    }
    if !app.demo {
        keys.push(Span::styled("   N ntfy", Style::new().fg(TEXT)));
    }
    if app.demo && area.width >= 48 {
        keys.push(Span::styled(
            crate::tr!("   Space", "   Espaço"),
            Style::new().fg(TEXT),
        ));
        keys.push(Span::styled(
            crate::tr!(" simulate", " simular"),
            Style::new().fg(MUTED),
        ));
    } else if app.voice_enabled && area.width >= 64 {
        keys.push(Span::styled(
            crate::tr!("   Space", "   Espaço"),
            Style::new().fg(TEXT),
        ));
        keys.push(Span::styled(
            crate::tr!(" stop speech", " parar voz"),
            Style::new().fg(MUTED),
        ));
    }
    let keys = Line::from(keys);
    let show_local = area.width >= 72 && keys.width() + 28 <= usize::from(area.width);
    line_at(frame, keys, area, 0);
    if show_local {
        line_at(
            frame,
            Line::from(if app.transcription_enabled && !app.demo {
                format!(
                    "{} · {}",
                    crate::i18n::speech_language(),
                    app.speech_provider
                )
            } else {
                crate::tr!("LOCAL · audio not recorded", "LOCAL · áudio não gravado").into()
            })
            .fg(MUTED)
            .right_aligned(),
            Rect::new(area.right() - 26, area.y, 26, 1),
            0,
        );
    }
}
