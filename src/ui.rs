use crate::app::App;
use crate::worker::{AnswerPhase, ResearchPhase, SpeakerPhase, TranscriptionPhase, VoicePhase};
use ratatui::{
    Frame,
    layout::{Constraint, Layout, Rect},
    style::{Color, Style, Stylize},
    text::{Line, Span},
    widgets::{Block, BorderType, Borders, Paragraph, Wrap},
};
use std::time::Instant;

pub(crate) const BACKGROUND: Color = Color::Rgb(18, 18, 18);
pub(crate) const PANEL: Color = Color::Rgb(28, 28, 28);
const AUDIO_BACKGROUND: Color = Color::Rgb(34, 34, 34);
const ACTIVATION_BACKGROUND: Color = Color::Rgb(42, 42, 42);
const TRANSCRIPT_BACKGROUND: Color = Color::Rgb(28, 28, 28);
pub(crate) const BORDER: Color = Color::Rgb(60, 60, 60);
pub(crate) const TEXT: Color = Color::Rgb(225, 234, 244);
pub(crate) const MUTED: Color = Color::Rgb(139, 157, 178);
pub(crate) const CYAN: Color = Color::Rgb(99, 218, 212);
const VOICE: Color = Color::Rgb(185, 156, 219);
const VOICE_HISTORY: Color = Color::Rgb(110, 88, 138);
pub(crate) const GREEN: Color = Color::Rgb(146, 230, 174);
pub(crate) const AMBER: Color = Color::Rgb(244, 196, 112);
pub(crate) const RED: Color = Color::Rgb(246, 133, 143);

pub fn draw(frame: &mut Frame, app: &mut App, now: Instant) -> crate::collection::HitMap {
    if app.collection.is_some() {
        return crate::collection_ui::draw(frame, app, now);
    }
    let area = frame.area();
    frame.render_widget(Block::new().bg(BACKGROUND).fg(TEXT), area);
    if area.width < 36 || area.height < 16 {
        frame.render_widget(
            Paragraph::new("XUPON\nAmplie o terminal para 36 × 16.\nQ para sair.")
                .fg(MUTED)
                .wrap(Wrap { trim: true }),
            area,
        );
        if let Some(panel) = &app.weather
            && panel.visible
        {
            crate::weather::draw(frame, panel, app);
        }
        if let Some(panel) = &app.calendar
            && panel.visible
        {
            crate::calendar::draw(frame, panel, now, app);
        }
        if let Some(panel) = &app.ntfy
            && panel.visible
        {
            crate::ntfy::draw(frame, panel, app);
        }
        return crate::collection::HitMap::default();
    }

    let content = inset(
        area,
        u16::from(area.width >= 38),
        u16::from(area.height >= 18),
    );
    let wide = content.width >= 64;
    let notice_height = if app.error
        || (!app.demo
            && (app.last_chime_reason.is_some()
                || app.context_reset_at.is_some()
                || !app.detail.is_empty()
                || !app.context_message.is_empty()))
    {
        2
    } else {
        0
    };
    let speaker_height = Paragraph::new(speaker_line(app))
        .wrap(Wrap { trim: true })
        .line_count(content.width)
        .clamp(1, 2) as u16;
    let audio_height = (content.height * 2 / 5).max(5);
    let research_height = u16::from(app.research_phase.is_some());
    if wide {
        let [main, stats, speaker, transcript, notice, footer] = Layout::vertical([
            Constraint::Length(audio_height),
            Constraint::Length(1),
            Constraint::Length(speaker_height),
            Constraint::Min(3 + research_height),
            Constraint::Length(notice_height),
            Constraint::Length(1),
        ])
        .areas(content);
        let [audio, activation] = Layout::horizontal([
            Constraint::Min(32),
            Constraint::Length((content.width / 3).clamp(26, 36)),
        ])
        .spacing(1)
        .areas(main);
        draw_audio(frame, app, audio);
        draw_activation(frame, app, now, activation, true);
        draw_stats(frame, app, now, stats);
        draw_speaker(frame, app, speaker);
        draw_transcript(frame, app, transcript);
        draw_notice(frame, app, notice);
        draw_footer(frame, app, footer);
    } else {
        let [
            activation,
            audio,
            stats,
            speaker,
            transcript,
            notice,
            footer,
        ] = Layout::vertical([
            Constraint::Length(3),
            Constraint::Length(
                audio_height.min(
                    content
                        .height
                        .saturating_sub(8 + speaker_height + notice_height + research_height),
                ),
            ),
            Constraint::Length(1),
            Constraint::Length(speaker_height),
            Constraint::Min(3 + research_height),
            Constraint::Length(notice_height),
            Constraint::Length(1),
        ])
        .areas(content);
        draw_activation(frame, app, now, activation, false);
        draw_audio(frame, app, audio);
        draw_stats(frame, app, now, stats);
        draw_speaker(frame, app, speaker);
        draw_transcript(frame, app, transcript);
        draw_notice(frame, app, notice);
        draw_footer(frame, app, footer);
    }
    if let Some(panel) = &app.weather
        && panel.visible
    {
        crate::weather::draw(frame, panel, app);
    }
    if let Some(panel) = &app.calendar
        && panel.visible
    {
        crate::calendar::draw(frame, panel, now, app);
    }
    if let Some(panel) = &app.ntfy
        && panel.visible
    {
        crate::ntfy::draw(frame, panel, app);
    }
    crate::collection::HitMap::default()
}

pub(crate) fn line_at(frame: &mut Frame, line: Line<'_>, area: Rect, y: u16) {
    if y < area.height {
        frame.render_widget(
            Paragraph::new(line),
            Rect::new(area.x, area.y + y, area.width, 1),
        );
    }
}

fn inset(area: Rect, horizontal: u16, vertical: u16) -> Rect {
    area.inner(ratatui::layout::Margin::new(horizontal, vertical))
}

pub(crate) fn panel(frame: &mut Frame, area: Rect, title: &str, accent: Color) -> Rect {
    let block = Block::new()
        .borders(Borders::ALL)
        .border_type(BorderType::Rounded)
        .border_style(Style::new().fg(BORDER))
        .title(Line::from(format!(" {title} ")).fg(accent))
        .bg(PANEL);
    let inner = block.inner(area);
    frame.render_widget(block, area);
    inset(inner, 1, 0)
}

fn section(frame: &mut Frame, area: Rect, title: &str, accent: Color) -> Rect {
    line_at(frame, Line::from(title).fg(accent).bold(), area, 0);
    Rect::new(
        area.x,
        area.y + u16::from(area.height > 0),
        area.width,
        area.height.saturating_sub(1),
    )
}

fn surface(frame: &mut Frame, area: Rect, background: Color) -> Rect {
    frame.render_widget(Block::new().bg(background), area);
    inset(area, 1, 0)
}

/// Compact live audio feedback in the otherwise unused second row of overlay headers.
pub(crate) fn draw_audio_strip(frame: &mut Frame, app: &App, header: Rect) {
    if header.height < 2 || header.width < 4 {
        return;
    }
    let area = Rect::new(header.x + 1, header.y + 1, header.width - 2, 1);
    let speaking = app.voice_audio_active();
    let (label, color) = if speaking {
        (
            if app.error_notice_started {
                "Aviso do sistema"
            } else {
                "Xupon falando"
            },
            VOICE,
        )
    } else if app.error {
        ("Mic indisponível", RED)
    } else if app.demo {
        ("Mic · demo", AMBER)
    } else if app.microphone_recovering {
        ("Mic reconectando", AMBER)
    } else if app.listening {
        ("Mic ativo", CYAN)
    } else {
        ("Mic conectando", MUTED)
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

pub(crate) fn draw_audio(frame: &mut Frame, app: &App, area: Rect) {
    let (title, accent) = if app.collection.is_some() {
        ("MICROFONE", CYAN)
    } else if app.error {
        ("MICROFONE · ERRO", RED)
    } else if app.demo {
        ("MICROFONE · DEMO", AMBER)
    } else if app.microphone_recovering {
        ("MICROFONE · RECONECTANDO", AMBER)
    } else if app.voice_audio_active() {
        (
            if app.error_notice_started {
                "SISTEMA · AVISO"
            } else {
                "XUPON · FALANDO"
            },
            VOICE,
        )
    } else if app.listening {
        ("MICROFONE · ATIVO", CYAN)
    } else {
        ("MICROFONE · CONECTANDO", MUTED)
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
        "Captura desativada no modo demo"
    } else if app.collection.is_some() {
        "Parado · esquerdo em qualquer ponto"
    } else {
        "Aguardando entrada de áudio"
    };
    let device = if app.error {
        "Entrada de áudio indisponível"
    } else {
        device
    };
    let device = if app.voice_audio_active() && app.listening {
        format!("Mic ativo · {device}")
    } else {
        device.to_owned()
    };
    line_at(frame, Line::from(device).fg(TEXT), inner, 0);
    let output_line =
        !app.output_device.is_empty() && inner.height >= 6 && app.collection.is_none();
    if output_line {
        line_at(
            frame,
            Line::from(format!("Saída · {}", app.output_device)).fg(MUTED),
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
        line_at(frame, Line::from("VOLUME RECENTE").fg(MUTED), inner, 2);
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
        line_at(frame, Line::from("baixo").fg(MUTED), left, 0);
        line_at(
            frame,
            Line::from("alto").fg(MUTED).right_aligned(),
            right,
            0,
        );
    }
}

/// Histórico do nível RMS recebido, não uma forma de onda sintética.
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

fn level_ratio(db: f32) -> f32 {
    ((db + 65.0) / 65.0).clamp(0.0, 1.0)
}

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

fn draw_activation(frame: &mut Frame, app: &App, now: Instant, area: Rect, show_title: bool) {
    let capturing = app.speech_phase == TranscriptionPhase::Capturing;
    let followup_label = format!("Pode continuar · {} s", app.conversation_remaining);
    let confirmed = app.confirming(now) || capturing;
    let (label, accent) = if app.error {
        ("Detector indisponível", RED)
    } else if capturing {
        ("Ouvindo comando", GREEN)
    } else if app.speech_phase == TranscriptionPhase::Transcribing {
        ("Transcrevendo…", AMBER)
    } else if app.conversation_remaining > 0 {
        (followup_label.as_str(), GREEN)
    } else if confirmed {
        (
            if app.demo {
                "Confirmação simulada"
            } else {
                "Palavra detectada!"
            },
            GREEN,
        )
    } else if app.demo {
        ("Espaço para simular", AMBER)
    } else if app.listening && app.model_loaded {
        ("Aguardando", CYAN)
    } else if app.listening {
        ("Aguardando modelo", AMBER)
    } else {
        ("Preparando…", MUTED)
    };
    let area = surface(frame, area, ACTIVATION_BACKGROUND);
    let inner = if show_title {
        section(frame, area, "ATIVAÇÃO", accent)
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
    let score = app.score.map_or_else(|| "—".into(), |s| format!("{s:.2}"));
    line_at(
        frame,
        Line::from(format!(
            "Score {score} / {:.2} · {}/{}",
            app.threshold(),
            app.confirmation_progress(),
            app.confirm_frames(),
        ))
        .fg(MUTED),
        inner,
        2,
    );
}

fn draw_transcript(frame: &mut Frame, app: &mut App, area: Rect) {
    let (title, text, accent) = if !app.transcription_enabled {
        (
            "TRANSCRIÇÃO DESATIVADA".into(),
            "Somente detecção local nesta sessão.".into(),
            MUTED,
        )
    } else if app.demo {
        (
            "ÚLTIMA TRANSCRIÇÃO".into(),
            "A demonstração não envia áudio para transcrição.".into(),
            MUTED,
        )
    } else {
        match app.speech_phase {
            TranscriptionPhase::Capturing => (
                "OUVINDO COMANDO · PARCIAL".into(),
                format!(
                    "{}\n{:.1}s · pausa {:.1}/1,0s",
                    if app.transcript.is_empty() {
                        "Pode falar…"
                    } else {
                        &app.transcript
                    },
                    app.speech_elapsed_ms as f32 / 1000.0,
                    app.speech_silence_ms as f32 / 1000.0
                ),
                GREEN,
            ),
            TranscriptionPhase::Transcribing => (
                format!("TRANSCREVENDO · {}", app.speech_provider.to_uppercase()),
                if app.transcript.is_empty() {
                    app.speech_message.clone()
                } else {
                    format!("{}\n{}", app.transcript, app.speech_message)
                },
                AMBER,
            ),
            TranscriptionPhase::Error => (
                "TRANSCRIÇÃO INDISPONÍVEL".into(),
                app.speech_message.clone(),
                RED,
            ),
            TranscriptionPhase::Done => (
                format!("ÚLTIMA ATIVAÇÃO · #{} · ↑↓ texto", app.detections),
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
                "ÚLTIMA TRANSCRIÇÃO".into(),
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
                "XUPON · GEMINI",
                if !app.streaming || app.answer_text.is_empty() {
                    "Gerando resposta…"
                } else {
                    app.answer_text.as_str()
                },
                AMBER,
            ),
            AnswerPhase::Done => ("XUPON · GEMINI", app.answer_text.as_str(), TEXT),
            AnswerPhase::Error => ("RESPOSTA INDISPONÍVEL", app.answer_message.as_str(), RED),
        };
        if !heading.is_empty() {
            lines.insert(0, Line::from("VOCÊ").fg(MUTED).bold());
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
                    VoicePhase::Generating if app.answer_phase == AnswerPhase::Generating => {
                        ("Aguardando resposta… · Espaço cancela voz", AMBER)
                    }
                    VoicePhase::Generating => ("Gerando voz… · Espaço cancela", AMBER),
                    VoicePhase::Waiting if app.error_notice_started => {
                        ("Aviso do sistema · falha no serviço", AMBER)
                    }
                    VoicePhase::Waiting => (app.voice_message.as_str(), AMBER),
                    VoicePhase::Playing if app.answer_phase == AnswerPhase::Generating => {
                        ("Falando · texto chegando · Espaço interrompe", GREEN)
                    }
                    VoicePhase::Playing => ("Falando · Espaço interrompe", GREEN),
                    VoicePhase::Done => ("Voz concluída", MUTED),
                    VoicePhase::Cancelled => ("Voz interrompida", MUTED),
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
                lines.push(Line::from("FONTES · OPENCODE").fg(MUTED).bold());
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

fn research_line(app: &App, width: u16) -> Option<Line<'static>> {
    if app.research_tool == "play_tv" {
        let (status, color) = match app.research_phase? {
            ResearchPhase::Searching => ("preparando jogo…", AMBER),
            ResearchPhase::Done => ("ação verificada", GREEN),
            ResearchPhase::Error => ("precisa de atenção", AMBER),
        };
        return Some(Line::from(format!("Play TV · {status}")).fg(color));
    }
    let (status, color) = match app.research_phase? {
        ResearchPhase::Searching if width >= 36 => ("pesquisando na internet…", AMBER),
        ResearchPhase::Searching => ("pesquisando…", AMBER),
        ResearchPhase::Done => ("pesquisa concluída", GREEN),
        ResearchPhase::Error => ("falha na pesquisa", AMBER),
    };
    let mut text = format!("OpenCode · {status}");
    if app.research_phase == Some(ResearchPhase::Done) && !app.research_sources.is_empty() {
        let count = app.research_sources.len();
        let suffix = format!(" · {count} {}", if count == 1 { "fonte" } else { "fontes" });
        if text.chars().count() + suffix.chars().count() <= usize::from(width) {
            text.push_str(&suffix);
        }
    }
    Some(Line::from(text).fg(color))
}

fn draw_stats(frame: &mut Frame, app: &App, now: Instant, area: Rect) {
    let last_text = app.last_detection.map_or_else(
        || "—".into(),
        |last| {
            let seconds = now.saturating_duration_since(last).as_secs();
            if seconds < 2 {
                "agora".into()
            } else if seconds < 60 {
                format!("há {seconds}s")
            } else {
                format!("há {}min", seconds / 60)
            }
        },
    );
    let activations = format!("Ativações {} · última {last_text}", app.detections);
    let context = if app.transcription_enabled && !app.demo {
        Some(if app.context_active {
            let minutes = app.context_remaining_seconds.div_ceil(60);
            let questions = if app.context_turns == 1 {
                "pergunta"
            } else {
                "perguntas"
            };
            let label = if app.context_reset_at.is_some() {
                "Novo contexto"
            } else {
                "Contexto"
            };
            format!(
                "{label} · {minutes} min · {} {questions}",
                app.context_turns
            )
        } else if app.context_was_active {
            "Contexto encerrado".into()
        } else {
            "Sem conversa ativa".into()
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

fn speaker_line(app: &App) -> Line<'static> {
    if !app.transcription_enabled || app.demo {
        return Line::default();
    }
    let (label, color) = match app.speaker_phase {
        SpeakerPhase::Idle => ("Voz · aguardando fala", MUTED),
        SpeakerPhase::Identifying => ("Voz · identificando…", AMBER),
        SpeakerPhase::Known => ("Voz conhecida", GREEN),
        SpeakerPhase::Unknown => ("Voz desconhecida", MUTED),
        SpeakerPhase::Error => ("Identificação indisponível", AMBER),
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

fn draw_speaker(frame: &mut Frame, app: &App, area: Rect) {
    frame.render_widget(
        Paragraph::new(speaker_line(app)).wrap(Wrap { trim: true }),
        area,
    );
}

fn draw_notice(frame: &mut Frame, app: &App, area: Rect) {
    if area.is_empty() {
        return;
    }
    if !app.error && !app.demo && !app.context_message.is_empty() {
        let inner = section(frame, area, "MEMÓRIA DA CONVERSA", AMBER);
        frame.render_widget(
            Paragraph::new(app.context_message.as_str())
                .fg(AMBER)
                .wrap(Wrap { trim: true }),
            inner,
        );
        return;
    }
    if !app.error && !app.demo && app.context_reset_at.is_some() {
        let inner = section(frame, area, "CONTEXTO REINICIADO", GREEN);
        frame.render_widget(Paragraph::new("Nova conversa iniciada.").fg(GREEN), inner);
        return;
    }
    if !app.error
        && !app.demo
        && let Some(reason) = &app.last_chime_reason
    {
        let inner = section(frame, area, "ÚLTIMO AVISO SONORO", AMBER);
        frame.render_widget(Paragraph::new(reason.as_str()).fg(AMBER), inner);
        return;
    }
    let (title, accent) = if app.error {
        ("PRECISA DE ATENÇÃO", RED)
    } else if app.demo {
        ("SOMENTE INTERFACE", AMBER)
    } else if app.listening && !app.model_loaded {
        ("MICROFONE ATIVO · DETECÇÃO PENDENTE", AMBER)
    } else if app.listening {
        ("AVISO", AMBER)
    } else {
        ("INICIANDO", MUTED)
    };
    let title = if area.width < 44 && app.listening && !app.model_loaded {
        "MICROFONE ATIVO · SEM MODELO"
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

fn draw_footer(frame: &mut Frame, app: &App, area: Rect) {
    let mut keys = vec![
        Span::styled("Q / Esc", Style::new().fg(TEXT)),
        Span::styled(" sair", Style::new().fg(MUTED)),
        Span::styled("   -/+", Style::new().fg(TEXT)),
        Span::styled(" exigência", Style::new().fg(MUTED)),
    ];
    if app.weather.is_some() {
        keys.push(Span::styled("   W clima", Style::new().fg(TEXT)));
    }
    if !app.demo && area.width >= 70 {
        keys.push(Span::styled("   C agenda", Style::new().fg(TEXT)));
    }
    if !app.demo {
        keys.push(Span::styled("   N ntfy", Style::new().fg(TEXT)));
    }
    if app.demo && area.width >= 48 {
        keys.push(Span::styled("   Espaço", Style::new().fg(TEXT)));
        keys.push(Span::styled(" simular", Style::new().fg(MUTED)));
    } else if app.voice_enabled && area.width >= 64 {
        keys.push(Span::styled("   Espaço", Style::new().fg(TEXT)));
        keys.push(Span::styled(" parar voz", Style::new().fg(MUTED)));
    }
    let keys = Line::from(keys);
    let show_local = area.width >= 72 && keys.width() + 28 <= usize::from(area.width);
    line_at(frame, keys, area, 0);
    if show_local {
        line_at(
            frame,
            Line::from(if app.transcription_enabled && !app.demo {
                format!("pt-BR · {}", app.speech_provider)
            } else {
                "LOCAL · áudio não gravado".into()
            })
            .fg(MUTED)
            .right_aligned(),
            Rect::new(area.right() - 26, area.y, 26, 1),
            0,
        );
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use clap::Parser;
    use ratatui::{Terminal, backend::TestBackend};

    #[test]
    fn spoken_output_uses_purple_real_levels_then_returns_to_cyan_microphone() {
        use crate::worker::WorkerEvent;
        let now = Instant::now();
        for overlay in ["main", "weather", "calendar", "ntfy"] {
            for (width, height) in [(36, 16), (66, 16), (100, 28)] {
                let mut app = App::new(&crate::cli::Args::parse_from(["xupon"]));
                app.detail.clear();
                app.device = "Microfone de teste".into();
                app.answer_phase = AnswerPhase::Generating;
                app.voice_phase = VoicePhase::Waiting;
                app.handle(
                    WorkerEvent::Frame {
                        level_db: -40.0,
                        score: None,
                        sequence: 1,
                    },
                    now,
                );
                app.handle(
                    WorkerEvent::VoiceLevel {
                        id: 0,
                        level_db: -12.0,
                        playing: true,
                    },
                    now,
                );
                if overlay == "calendar" {
                    app.handle(
                        WorkerEvent::Calendar {
                            id: 0,
                            phase: ResearchPhase::Searching,
                            message: String::new(),
                            data: None,
                        },
                        now,
                    );
                }
                match overlay {
                    "ntfy" => {
                        let mut panel = crate::ntfy::Panel::new(crate::ntfy::Origin::View(1));
                        panel.update(
                            ResearchPhase::Done,
                            String::new(),
                            Some(crate::ntfy::fixture()),
                        );
                        app.ntfy = Some(panel);
                    }
                    "weather" => app.handle(
                        WorkerEvent::Weather {
                            id: 0,
                            phase: ResearchPhase::Done,
                            message: String::new(),
                            data: Some(
                                serde_json::from_str(include_str!(
                                    "../tests/fixtures/weather.json"
                                ))
                                .unwrap(),
                            ),
                        },
                        now,
                    ),
                    "calendar" => app.handle(
                        WorkerEvent::Calendar {
                            id: 0,
                            phase: ResearchPhase::Done,
                            message: String::new(),
                            data: Some(
                                serde_json::from_str(include_str!(
                                    "../tests/fixtures/calendar.json"
                                ))
                                .unwrap(),
                            ),
                        },
                        now,
                    ),
                    _ => {}
                }
                let mut terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
                terminal
                    .draw(|frame| {
                        draw(frame, &mut app, now);
                    })
                    .unwrap();
                let buffer = terminal.backend().buffer();
                let content = buffer
                    .content()
                    .iter()
                    .map(|cell| cell.symbol())
                    .collect::<String>();
                let expected = if overlay == "main" {
                    vec!["XUPON · FALANDO", "Mic ativo", "-12 dBFS"]
                } else if width >= 40 {
                    vec!["Xupon falando", "-12 dBFS"]
                } else {
                    vec!["-12 dBFS"]
                };
                for expected in expected {
                    assert!(content.contains(expected), "{width}×{height}: {content}");
                }
                assert!(
                    buffer
                        .content()
                        .iter()
                        .any(|cell| (cell.symbol() == "━" || cell.symbol() == "▇")
                            && cell.fg == VOICE)
                );
                app.handle(
                    WorkerEvent::VoiceLevel {
                        id: 0,
                        level_db: -90.0,
                        playing: false,
                    },
                    now,
                );
                terminal
                    .draw(|frame| {
                        draw(frame, &mut app, now);
                    })
                    .unwrap();
                let buffer = terminal.backend().buffer();
                let content = buffer
                    .content()
                    .iter()
                    .map(|cell| cell.symbol())
                    .collect::<String>();
                if overlay == "main" {
                    assert!(content.contains("MICROFONE · ATIVO"));
                } else if width >= 40 {
                    assert!(content.contains("Mic ativo"));
                }
                assert!(content.contains("-40 dBFS"));
                assert!(
                    !buffer
                        .content()
                        .iter()
                        .any(|cell| cell.fg == VOICE || cell.fg == VOICE_HISTORY)
                );
                assert!(
                    buffer
                        .content()
                        .iter()
                        .any(|cell| (cell.symbol() == "━" || cell.symbol() == "▄")
                            && cell.fg == CYAN)
                );
            }
        }
    }

    #[test]
    fn context_reset_is_visible_in_compact_and_wide_layouts() {
        for (width, height) in [(36, 16), (70, 20), (120, 40)] {
            let now = Instant::now();
            let mut app = App::new(&crate::cli::Args::parse_from(["xupon"]));
            app.detail.clear();
            app.listening = true;
            app.context_active = true;
            app.context_remaining_seconds = 3600;
            app.context_turns = 1;
            app.context_reset_at = Some(now);
            app.last_chime_reason = Some("Aviso antigo".into());
            let mut terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
            terminal
                .draw(|frame| {
                    draw(frame, &mut app, now);
                })
                .unwrap();
            let buffer = terminal.backend().buffer();
            let text = buffer
                .content()
                .iter()
                .map(|cell| cell.symbol())
                .collect::<String>();
            for expected in [
                "CONTEXTO REINICIADO",
                "Nova conversa iniciada.",
                "Novo contexto",
            ] {
                assert!(text.contains(expected), "{width}×{height}: {text}");
            }
            assert!(buffer.content().iter().any(|cell| cell.fg == GREEN));
            assert!(!text.contains("Aviso antigo"));
        }
    }

    #[test]
    fn play_tv_has_its_own_status_in_the_tool_bar() {
        let mut app = App::new(&crate::cli::Args::parse_from(["xupon"]));
        app.research_tool = "play_tv".into();
        for (phase, expected) in [
            (ResearchPhase::Searching, "preparando jogo"),
            (ResearchPhase::Done, "ação verificada"),
            (ResearchPhase::Error, "precisa de atenção"),
        ] {
            app.research_phase = Some(phase);
            let text = research_line(&app, 36).unwrap().to_string();
            assert!(text.contains("Play TV"));
            assert!(text.contains(expected));
            assert!(!text.contains("pesquisa"));
        }
    }

    #[test]
    fn research_status_stays_visible_with_answer_context_speaker_and_scroll() {
        for (width, height) in [(36, 16), (66, 16), (100, 28)] {
            let mut app = App::new(&crate::cli::Args::parse_from(["xupon"]));
            app.detail.clear();
            app.streaming = true;
            app.speech_phase = TranscriptionPhase::Done;
            app.transcript = "Qual a previsão? ".repeat(20);
            app.speaker_phase = SpeakerPhase::Known;
            app.speaker_id = "locutor-teste".into();
            app.context_active = true;
            app.context_remaining_seconds = 3600;
            app.context_turns = 1;
            app.last_chime_reason = Some("Pausa sem fala · 512ms".into());
            let mut terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
            let render = |terminal: &mut Terminal<TestBackend>, app: &mut App| {
                terminal
                    .draw(|frame| {
                        draw(frame, app, Instant::now());
                    })
                    .unwrap();
                terminal
                    .backend()
                    .buffer()
                    .content()
                    .iter()
                    .map(|cell| cell.symbol())
                    .collect::<String>()
            };
            app.research_phase = Some(ResearchPhase::Searching);
            app.answer_phase = AnswerPhase::Generating;
            app.voice_phase = VoicePhase::Waiting;
            app.voice_message = "Um momento.".into();
            app.answer_scroll_pending = true;
            let content = render(&mut terminal, &mut app);
            for expected in [
                "OpenCode · pesquisando",
                "Contexto · 60 min",
                "locutor-teste",
                "Um momento.",
            ] {
                assert!(content.contains(expected), "{width}×{height}: {content}");
            }
            app.research_phase = Some(ResearchPhase::Done);
            app.research_sources = vec![crate::worker::ResearchSource {
                title: "Fonte consultada".into(),
                url: "https://example.org/".into(),
            }];
            app.answer_phase = AnswerPhase::Done;
            app.answer_text = "Chuva na parte da tarde. ".repeat(10);
            app.voice_phase = VoicePhase::Done;
            app.answer_scroll_pending = true;
            let content = render(&mut terminal, &mut app);
            for expected in ["OpenCode · pesquisa concluída", "Chuva", "locutor-teste"] {
                assert!(content.contains(expected), "{width}×{height}: {content}");
            }
            app.transcript_scroll = u16::MAX;
            let content = render(&mut terminal, &mut app);
            assert!(
                content.contains("OpenCode · pesquisa concluída"),
                "{width}×{height}: {content}"
            );
            assert!(
                content.contains("https://example.org/"),
                "{width}×{height}: {content}"
            );
            app.research_phase = Some(ResearchPhase::Error);
            app.research_message = "A pesquisa falhou.".into();
            app.research_sources.clear();
            app.transcript_scroll = 0;
            let content = render(&mut terminal, &mut app);
            assert!(
                content.contains("OpenCode · falha na pesquisa"),
                "{width}×{height}: {content}"
            );
            app.research_phase = None;
            app.research_message.clear();
            assert!(!render(&mut terminal, &mut app).contains("OpenCode"));
        }
    }

    #[test]
    fn completed_research_shows_model_choice_and_attempt_count_with_wrapping() {
        for width in [36, 80] {
            for (model, pricing) in [
                ("opencode/big-pickle", "gratuito"),
                ("opencode/glm-5.3-flash", "reserva"),
            ] {
                let mut app = App::new(&crate::cli::Args::parse_from(["xupon", "--no-voice"]));
                app.speech_phase = TranscriptionPhase::Done;
                app.transcript = "Pesquise isso.".into();
                app.answer_phase = AnswerPhase::Done;
                app.answer_text = "Resultado da pesquisa.".into();
                app.research_phase = Some(ResearchPhase::Done);
                app.research_message = format!("Modelo: {model} · {pricing} · 2 tentativas");
                app.research_sources = vec![crate::worker::ResearchSource {
                    title: "Fonte".into(),
                    url: "https://example.org/".into(),
                }];
                let mut terminal = Terminal::new(TestBackend::new(width, 16)).unwrap();
                terminal
                    .draw(|frame| draw_transcript(frame, &mut app, frame.area()))
                    .unwrap();
                let content: String = terminal
                    .backend()
                    .buffer()
                    .content()
                    .iter()
                    .map(|cell| cell.symbol())
                    .collect();
                assert!(content.contains("OpenCode · pesquisa concluída"));
                assert!(content.contains("Modelo:"), "{width}: {content}");
                assert!(content.contains(model), "{width}: {content}");
                assert!(content.contains(pricing), "{width}: {content}");
                assert!(content.contains("2 tentativas"), "{width}: {content}");
                assert!(content.contains("FONTES · OPENCODE"), "{width}: {content}");
                assert!(
                    content.contains("https://example.org/"),
                    "{width}: {content}"
                );
            }
        }
    }

    #[test]
    fn context_timer_and_storage_warning_fit_without_hiding_speaker_or_transcript() {
        for (width, height) in [(36, 16), (66, 16), (100, 28)] {
            let mut app = App::new(&crate::cli::Args::parse_from(["xupon"]));
            app.detail.clear();
            app.speech_phase = TranscriptionPhase::Done;
            app.transcript = "Minha pergunta".into();
            app.speaker_phase = SpeakerPhase::Known;
            app.speaker_id = "locutor-teste".into();
            let mut terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
            let render = |terminal: &mut Terminal<TestBackend>, app: &mut App| {
                terminal
                    .draw(|frame| {
                        draw(frame, app, Instant::now());
                    })
                    .unwrap();
                terminal
                    .backend()
                    .buffer()
                    .content()
                    .iter()
                    .map(|cell| cell.symbol())
                    .collect::<String>()
            };
            assert!(render(&mut terminal, &mut app).contains("Sem conversa ativa"));
            app.context_active = true;
            app.context_was_active = true;
            app.context_remaining_seconds = 3541;
            app.context_turns = 3;
            let content = render(&mut terminal, &mut app);
            assert!(
                content.contains("Contexto · 60 min · 3 perguntas"),
                "{width}×{height}: {content}"
            );
            assert!(
                content.contains("locutor-teste"),
                "{width}×{height}: {content}"
            );
            assert!(
                content.contains("Minha pergunta"),
                "{width}×{height}: {content}"
            );
            app.context_message = "Memória apenas em RAM.".into();
            let content = render(&mut terminal, &mut app);
            assert!(
                content.contains("MEMÓRIA DA CONVERSA"),
                "{width}×{height}: {content}"
            );
            assert!(
                content.contains("Memória apenas em RAM."),
                "{width}×{height}: {content}"
            );
            assert!(
                content.contains("locutor-teste"),
                "{width}×{height}: {content}"
            );
            app.context_active = false;
            let content = render(&mut terminal, &mut app);
            assert!(
                content.contains("Contexto encerrado"),
                "{width}×{height}: {content}"
            );
        }
    }

    #[test]
    fn speaker_identity_stays_visible_while_answer_scrolls_in_both_layouts() {
        for (width, height) in [(36, 16), (66, 16), (100, 28)] {
            let mut app = App::new(&crate::cli::Args::parse_from(["xupon"]));
            app.detail.clear();
            app.speech_phase = TranscriptionPhase::Done;
            app.transcript = "Um pedido longo. ".repeat(20);
            app.answer_phase = AnswerPhase::Done;
            app.answer_text = "Uma resposta longa. ".repeat(20);
            let mut terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
            for (phase, speaker_id, expected) in [
                (SpeakerPhase::Idle, "", "Voz · aguardando fala"),
                (SpeakerPhase::Identifying, "", "Voz · identificando…"),
                (SpeakerPhase::Known, "alex", "Voz conhecida · ID: alex"),
                (
                    SpeakerPhase::Unknown,
                    "speaker_0",
                    "Voz desconhecida · ID: speaker_0",
                ),
                (SpeakerPhase::Error, "", "Identificação indisponível"),
            ] {
                app.speaker_phase = phase;
                app.speaker_id = speaker_id.into();
                app.speaker_message = if phase == SpeakerPhase::Error {
                    "Sem conexão".into()
                } else {
                    String::new()
                };
                app.answer_scroll_pending = true;
                terminal
                    .draw(|frame| {
                        draw(frame, &mut app, Instant::now());
                    })
                    .unwrap();
                let content = terminal
                    .backend()
                    .buffer()
                    .content()
                    .iter()
                    .map(|cell| cell.symbol())
                    .collect::<String>();
                assert!(content.contains(expected), "{width}×{height}: {content}");
                if phase == SpeakerPhase::Error {
                    assert!(
                        content
                            .split_whitespace()
                            .collect::<Vec<_>>()
                            .join(" ")
                            .contains("Sem conexão"),
                        "{width}×{height}: {content}"
                    );
                    assert!(!content.contains("Voz desconhecida"));
                }
            }
        }
    }

    #[test]
    fn new_answer_is_visible_in_small_terminal_and_question_can_be_scrolled_back() {
        for (width, height) in [(36, 16), (66, 16), (100, 28)] {
            let mut app = App::new(&crate::cli::Args::parse_from(["xupon"]));
            app.detail.clear();
            app.speech_phase = TranscriptionPhase::Done;
            app.transcript = "Estou falando sobre a França. ".repeat(12);
            app.last_chime_reason = Some("Pausa sem fala · 512ms".into());
            let mut terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
            for (phase, expected) in [
                (AnswerPhase::Generating, "Gerando resposta"),
                (AnswerPhase::Done, "Paris"),
                (AnswerPhase::Error, "Sem conexão"),
            ] {
                app.answer_phase = phase;
                app.answer_text = "Paris é a capital da França. ".repeat(12);
                app.answer_message = if phase == AnswerPhase::Error {
                    "Sem conexão".into()
                } else {
                    String::new()
                };
                app.answer_scroll_pending = true;
                terminal
                    .draw(|frame| {
                        draw(frame, &mut app, Instant::now());
                    })
                    .unwrap();
                let content = terminal
                    .backend()
                    .buffer()
                    .content()
                    .iter()
                    .map(|cell| cell.symbol())
                    .collect::<String>();
                assert!(content.contains(expected), "{width}×{height}: {content}");
                assert!(!app.answer_scroll_pending);
            }
            app.transcript_scroll = 0;
            terminal
                .draw(|frame| {
                    draw(frame, &mut app, Instant::now());
                })
                .unwrap();
            let content = terminal
                .backend()
                .buffer()
                .content()
                .iter()
                .map(|cell| cell.symbol())
                .collect::<String>();
            assert!(content.contains("VOCÊ"));
            assert!(content.contains("Estou falando"));
        }
    }

    #[test]
    fn transcript_remains_readable_and_scroll_is_clamped_in_both_layouts() {
        for (width, height) in [(36, 16), (65, 16), (66, 16), (96, 28), (160, 48)] {
            let mut app = App::new(&crate::cli::Args::parse_from(["xupon"]));
            app.detail.clear();
            app.speech_phase = TranscriptionPhase::Done;
            app.transcript = "Acenda a luz da sala. ".repeat(40);
            app.transcript_scroll = u16::MAX;
            let mut terminal = Terminal::new(TestBackend::new(width, height)).unwrap();
            terminal
                .draw(|frame| {
                    draw(frame, &mut app, Instant::now());
                })
                .unwrap();
            assert!(app.transcript_scroll < u16::MAX);
            let content = terminal
                .backend()
                .buffer()
                .content()
                .iter()
                .map(|cell| cell.symbol())
                .collect::<String>();
            assert!(content.contains("sala."));
            app.speech_phase = TranscriptionPhase::Capturing;
            app.transcript.clear();
            app.speech_elapsed_ms = 2000;
            terminal
                .draw(|frame| {
                    draw(frame, &mut app, Instant::now());
                })
                .unwrap();
            assert_eq!(app.transcript_scroll, 0);
            app.transcript = "Acenda a luz.".into();
            terminal
                .draw(|frame| {
                    draw(frame, &mut app, Instant::now());
                })
                .unwrap();
            let content = terminal
                .backend()
                .buffer()
                .content()
                .iter()
                .map(|cell| cell.symbol())
                .collect::<String>();
            assert!(content.contains("PARCIAL"));
            assert!(content.contains("Acenda a luz."));
            assert!(content.contains("/1,0s"));
            for reason in [
                "Pausa sem fala · 512ms",
                "Sem texto novo · 1000ms",
                "Sem fala/texto: 512/1000ms",
            ] {
                app.last_chime_reason = Some(reason.into());
                terminal
                    .draw(|frame| {
                        draw(frame, &mut app, Instant::now());
                    })
                    .unwrap();
                let content = terminal
                    .backend()
                    .buffer()
                    .content()
                    .iter()
                    .map(|cell| cell.symbol())
                    .collect::<String>();
                assert!(content.contains("ÚLTIMO AVISO SONORO"));
                assert!(content.contains(reason));
            }
        }
    }
}
