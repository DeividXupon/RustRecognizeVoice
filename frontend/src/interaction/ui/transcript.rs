//! Render the current utterance, answer and tool progress in the transcript area.

use super::*;

/// Lay out the visible conversation and progress lines within the transcript viewport.
pub(super) fn draw_transcript(frame: &mut Frame, app: &mut App, area: Rect) {
    let (title, text, accent) = if !app.transcription_enabled {
        (
            crate::tr!("TRANSCRIPTION DISABLED", "TRANSCRIÇÃO DESATIVADA").into(),
            crate::tr!(
                "Local detection only this session.",
                "Somente detecção local nesta sessão."
            )
            .into(),
            MUTED,
        )
    } else if app.demo {
        (
            crate::tr!("LATEST TRANSCRIPT", "ÚLTIMA TRANSCRIÇÃO").into(),
            crate::tr!(
                "Demo mode keeps the microphone closed.",
                "A demonstração não envia áudio para transcrição."
            )
            .into(),
            MUTED,
        )
    } else {
        match app.speech_phase {
            TranscriptionPhase::Capturing => (
                crate::tr!("LISTENING · PARTIAL", "OUVINDO COMANDO · PARCIAL").into(),
                crate::trf!(
                    "{}\n{:.1}s · pause {:.1}/1.0s",
                    "{}\n{:.1}s · pausa {:.1}/1,0s",
                    if app.transcript.is_empty() {
                        crate::tr!("Speak now…", "Pode falar…")
                    } else {
                        &app.transcript
                    },
                    app.speech_elapsed_ms as f32 / 1000.0,
                    app.speech_silence_ms as f32 / 1000.0
                ),
                GREEN,
            ),
            TranscriptionPhase::Transcribing => (
                crate::trf!(
                    "TRANSCRIBING · {}",
                    "TRANSCREVENDO · {}",
                    app.speech_provider.to_uppercase()
                ),
                if app.transcript.is_empty() {
                    app.speech_message.clone()
                } else {
                    format!("{}\n{}", app.transcript, app.speech_message)
                },
                AMBER,
            ),
            TranscriptionPhase::Error => (
                crate::tr!("TRANSCRIPTION UNAVAILABLE", "TRANSCRIÇÃO INDISPONÍVEL").into(),
                app.speech_message.clone(),
                RED,
            ),
            TranscriptionPhase::Done => (
                crate::trf!(
                    "LATEST ACTIVATION · #{} · ↑↓ text",
                    "ÚLTIMA ATIVAÇÃO · #{} · ↑↓ texto",
                    app.detections
                ),
                if app.transcript.is_empty() {
                    app.speech_message.clone()
                } else {
                    app.transcript.clone()
                },
                if app.transcript.is_empty() {
                    MUTED
                } else {
                    TEXT
                },
            ),
            TranscriptionPhase::Idle => (
                crate::tr!("LATEST TRANSCRIPT", "ÚLTIMA TRANSCRIÇÃO").into(),
                if app.speech_message.is_empty() {
                    "—".into()
                } else {
                    app.speech_message.clone()
                },
                MUTED,
            ),
        }
    };
    let area = surface(frame, area, TRANSCRIPT_BACKGROUND);
    let mut inner = section(frame, area, &title, accent);
    if let Some(line) = research_line(app, inner.width) {
        line_at(frame, line, inner, 0);
        inner.y = inner.y.saturating_add(u16::from(inner.height > 0));
        inner.height = inner.height.saturating_sub(1);
    }
    let mut lines: Vec<Line<'_>> = text
        .lines()
        .map(|line| Line::from(line).fg(accent))
        .collect();
    let mut answer_line = 0;
    if app.answer_enabled && app.speech_phase == TranscriptionPhase::Done {
        let (heading, answer, color) = match app.answer_phase {
            AnswerPhase::Idle => ("", "", MUTED),
            AnswerPhase::Generating => (
                "XUPON",
                if !app.streaming || app.answer_text.is_empty() {
                    crate::tr!("Generating reply…", "Gerando resposta…")
                } else {
                    app.answer_text.as_str()
                },
                AMBER,
            ),
            AnswerPhase::Done => ("XUPON", app.answer_text.as_str(), TEXT),
            AnswerPhase::Error => (
                crate::tr!("REPLY UNAVAILABLE", "RESPOSTA INDISPONÍVEL"),
                app.answer_message.as_str(),
                RED,
            ),
        };
        if !heading.is_empty() {
            lines.insert(0, Line::from(crate::tr!("YOU", "VOCÊ")).fg(MUTED).bold());
            lines.push(Line::from(""));
            answer_line = Paragraph::new(lines.clone())
                .wrap(Wrap { trim: true })
                .line_count(inner.width);
            if app.research_phase.is_none() || inner.height >= 3 {
                lines.push(Line::from(heading).fg(color).bold());
            }
            if app.voice_enabled
                && matches!(
                    app.answer_phase,
                    AnswerPhase::Generating | AnswerPhase::Done
                )
            {
                let (status, tint) = match app.voice_phase {
                    VoicePhase::Idle => ("", MUTED),
                    VoicePhase::Generating if app.answer_phase == AnswerPhase::Generating => (
                        crate::tr!(
                            "Waiting for reply… · Space stops speech",
                            "Aguardando resposta… · Espaço cancela voz"
                        ),
                        AMBER,
                    ),
                    VoicePhase::Generating => (
                        crate::tr!(
                            "Generating speech… · Space to stop",
                            "Gerando voz… · Espaço cancela"
                        ),
                        AMBER,
                    ),
                    VoicePhase::Waiting if app.error_notice_started => (
                        crate::tr!(
                            "System notice · service unavailable",
                            "Aviso do sistema · falha no serviço"
                        ),
                        AMBER,
                    ),
                    VoicePhase::Waiting => (app.voice_message.as_str(), AMBER),
                    VoicePhase::Playing if app.answer_phase == AnswerPhase::Generating => (
                        crate::tr!(
                            "Speaking · receiving text · Space to stop",
                            "Falando · texto chegando · Espaço interrompe"
                        ),
                        GREEN,
                    ),
                    VoicePhase::Playing => (
                        crate::tr!("Speaking · Space to stop", "Falando · Espaço interrompe"),
                        GREEN,
                    ),
                    VoicePhase::Done => (crate::tr!("Speech complete", "Voz concluída"), MUTED),
                    VoicePhase::Cancelled => {
                        (crate::tr!("Speech interrupted", "Voz interrompida"), MUTED)
                    }
                    VoicePhase::Error => (app.voice_message.as_str(), RED),
                };
                if !status.is_empty() {
                    lines.push(Line::from(status).fg(tint));
                }
            }
            lines.extend(answer.lines().map(|line| Line::from(line).fg(color)));
            if app.answer_phase == AnswerPhase::Done && !app.answer_message.is_empty() {
                lines.push(Line::from(app.answer_message.as_str()).fg(MUTED));
            }
            if matches!(
                app.research_phase,
                Some(ResearchPhase::Done | ResearchPhase::Error)
            ) && !app.research_message.is_empty()
            {
                let tint = if app.research_phase == Some(ResearchPhase::Error) {
                    AMBER
                } else {
                    MUTED
                };
                lines.push(Line::from(app.research_message.as_str()).fg(tint));
            }
            if !app.research_sources.is_empty() {
                lines.push(Line::from(""));
                lines.push(
                    Line::from(crate::tr!("SOURCES · OPENCODE", "FONTES · OPENCODE"))
                        .fg(MUTED)
                        .bold(),
                );
                for source in app.research_sources.iter().take(5) {
                    if !source.title.is_empty() {
                        lines.push(Line::from(source.title.as_str()).fg(MUTED));
                    }
                    lines.push(Line::from(source.url.as_str()).fg(CYAN));
                }
            }
        }
    }
    let paragraph = Paragraph::new(lines).wrap(Wrap { trim: true });
    let max_scroll = paragraph
        .line_count(inner.width)
        .saturating_sub(usize::from(inner.height));
    if app.answer_scroll_pending {
        app.transcript_scroll = answer_line.min(usize::from(u16::MAX)) as u16;
        app.answer_scroll_pending = false;
    }
    app.transcript_scroll = app
        .transcript_scroll
        .min(max_scroll.min(usize::from(u16::MAX)) as u16);
    frame.render_widget(paragraph.scroll((app.transcript_scroll, 0)), inner);
}

/// Format the current research phase and any available source summary.
pub(super) fn research_line(app: &App, width: u16) -> Option<Line<'static>> {
    if app.research_tool == "play_tv" {
        let (status, color) = match app.research_phase? {
            ResearchPhase::Searching => (crate::tr!("preparing game…", "preparando jogo…"), AMBER),
            ResearchPhase::Done => (crate::tr!("action verified", "ação verificada"), GREEN),
            ResearchPhase::Error => (crate::tr!("needs attention", "precisa de atenção"), AMBER),
        };
        return Some(Line::from(format!("Play TV · {status}")).fg(color));
    }
    let (status, color) = match app.research_phase? {
        ResearchPhase::Searching if width >= 36 => (
            crate::tr!("searching the web…", "pesquisando na internet…"),
            AMBER,
        ),
        ResearchPhase::Searching => (crate::tr!("searching…", "pesquisando…"), AMBER),
        ResearchPhase::Done => (crate::tr!("search complete", "pesquisa concluída"), GREEN),
        ResearchPhase::Error => (crate::tr!("search failed", "falha na pesquisa"), AMBER),
    };
    let mut text = format!("OpenCode · {status}");
    if app.research_phase == Some(ResearchPhase::Done) && !app.research_sources.is_empty() {
        let count = app.research_sources.len();
        let suffix = format!(
            " · {count} {}",
            if count == 1 {
                crate::tr!("source", "fonte")
            } else {
                crate::tr!("sources", "fontes")
            }
        );
        if text.chars().count() + suffix.chars().count() <= usize::from(width) {
            text.push_str(&suffix);
        }
    }
    Some(Line::from(text).fg(color))
}
