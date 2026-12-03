//! Render the live interaction alongside the terminal session history.

use super::*;
use crate::interaction::history::{push_sources, scroll_rows};
use ratatui::widgets::{Scrollbar, ScrollbarOrientation, ScrollbarState};

/// Lay out the visible conversation and progress lines within the transcript viewport.
pub(super) fn draw_transcript(frame: &mut Frame, app: &mut App, area: Rect) {
    let (title, text, accent) = if app.typed_turn {
        (
            crate::tr!("YOUR MESSAGE · ↑↓ text", "SUA MENSAGEM · ↑↓ texto").into(),
            app.transcript.clone(),
            TEXT,
        )
    } else if app.text_only {
        (
            crate::tr!("CONVERSATION", "CONVERSA").into(),
            String::new(),
            MUTED,
        )
    } else if !app.transcription_enabled {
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
    let title = if app.reviewing_transcript {
        crate::tr!("CONVERSATION · ↑↓ scroll", "CONVERSA · ↑↓ rolar")
    } else {
        &title
    };
    let mut inner = section(frame, area, title, accent);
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
            push_sources(&mut lines, &app.research_sources);
        }
    }
    app.transcript_area = inner;
    if inner.is_empty() {
        return;
    }
    let paragraph = Paragraph::new(lines).wrap(Wrap { trim: true });
    let archived_rows = app.history.rows(inner.width);
    let viewport_rows = usize::from(inner.height);
    let rows = archived_rows + paragraph.line_count(inner.width);
    let max_scroll = rows.saturating_sub(viewport_rows);
    app.transcript_scroll_limit = max_scroll;
    if !app.reviewing_transcript
        && (app.answer_scroll_pending || app.transcript_scroll < archived_rows)
    {
        app.transcript_scroll = archived_rows + answer_line;
    }
    app.answer_scroll_pending = false;
    app.transcript_scroll = app.transcript_scroll.min(max_scroll);
    let live = app.history.draw(frame, inner, app.transcript_scroll);
    if !live.is_empty() {
        let offset = app.transcript_scroll.saturating_sub(archived_rows);
        frame.render_widget(paragraph.scroll((scroll_rows(offset), 0)), live);
    }
    if max_scroll > 0 {
        let scrollbar = Scrollbar::new(ScrollbarOrientation::VerticalRight)
            .begin_symbol(None)
            .end_symbol(None)
            .thumb_style(MUTED);
        let mut state = ScrollbarState::new(max_scroll + 1)
            .position(app.transcript_scroll)
            .viewport_content_length(viewport_rows);
        frame.render_stateful_widget(
            scrollbar,
            Rect::new(inner.right(), inner.y, 1, inner.height),
            &mut state,
        );
    }
}

/// Format the current research phase and any available source summary.
pub(super) fn research_line(app: &App, width: u16) -> Option<Line<'static>> {
    let (status, color) = match app.research_phase? {
        ResearchPhase::Searching if width >= 36 => (
            crate::tr!("searching the web…", "pesquisando na internet…"),
            AMBER,
        ),
        ResearchPhase::Searching => (crate::tr!("searching…", "pesquisando…"), AMBER),
        ResearchPhase::Done => (crate::tr!("search complete", "pesquisa concluída"), GREEN),
        ResearchPhase::Error => (crate::tr!("search failed", "falha na pesquisa"), AMBER),
    };
    let mut text = format!("Web · {status}");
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
