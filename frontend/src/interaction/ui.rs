//! Compose the main terminal screen and overlays.

use crate::app::App;
use crate::worker::{AnswerPhase, ResearchPhase, SpeakerPhase, TranscriptionPhase, VoicePhase};
use ratatui::{
    Frame,
    layout::{Constraint, Layout, Rect},
    style::{Color, Style, Stylize},
    text::{Line, Span},
    widgets::{Block, Paragraph, Wrap},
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

/// Render the dashboard and visible panels.
pub fn draw(frame: &mut Frame, app: &mut App, now: Instant) {
    let area = frame.area();
    app.transcript_area = Rect::ZERO;
    app.new_session_button = Rect::ZERO;
    frame.render_widget(Block::new().bg(BACKGROUND).fg(TEXT), area);
    if !app.registration.is_empty() && !app.error && !app.stopped {
        let title = if app.verifying_secret {
            crate::tr!(" Confirm identity ", " Confirmar identidade ")
        } else {
            crate::tr!(" Voice registration ", " Cadastro por voz ")
        };
        let panel = Block::bordered().title(title).bg(PANEL).fg(TEXT);
        let inside = panel.inner(area);
        frame.render_widget(panel, area);
        let [header, prompt, hint] = Layout::vertical([
            Constraint::Length(2),
            Constraint::Min(1),
            Constraint::Length(2),
        ])
        .areas(inside);
        draw_audio_strip(frame, app, header);
        frame.render_widget(
            Paragraph::new(app.registration.as_str()).wrap(Wrap { trim: true }),
            prompt,
        );
        let action = if app.speech_phase == TranscriptionPhase::Error
            || (app.speech_phase == TranscriptionPhase::Done && app.transcript.is_empty())
        {
            crate::tr!(
                "Say “Xupon” to try again.",
                "Diga “Xupon” para tentar novamente."
            )
        } else if app.verifying_secret {
            crate::tr!(
                "Say “cancel request” to exit.",
                "Diga “cancelar pedido” para sair."
            )
        } else {
            crate::tr!(
                "Say “cancel registration” to exit.",
                "Diga “cancelar cadastro” para sair."
            )
        };
        frame.render_widget(Paragraph::new(action).fg(MUTED), hint);
        return;
    }
    if area.width < 36 || area.height < 16 {
        frame.render_widget(
            Paragraph::new(crate::tr!(
                "XUPON\nEnlarge the terminal to 36 × 16.\nPress Q to exit.",
                "XUPON\nAmplie o terminal para 36 × 16.\nQ para sair."
            ))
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
        return;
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
    let composer_height = if app.can_compose() { 2 } else { 0 };
    if app.text_only {
        let [transcript, composer, notice, footer] = Layout::vertical([
            Constraint::Min(3 + research_height),
            Constraint::Length(composer_height),
            Constraint::Length(notice_height),
            Constraint::Length(1),
        ])
        .areas(content);
        draw_transcript(frame, app, transcript);
        app.new_session_button = app.composer.draw(frame, composer, app.text_ready);
        draw_notice(frame, app, notice);
        draw_footer(frame, app, footer);
    } else if wide {
        let [main, stats, speaker, transcript, composer, notice, footer] = Layout::vertical([
            Constraint::Length(audio_height),
            Constraint::Length(1),
            Constraint::Length(speaker_height),
            Constraint::Min(3 + research_height),
            Constraint::Length(composer_height),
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
        app.new_session_button = app.composer.draw(frame, composer, app.text_ready);
        draw_notice(frame, app, notice);
        draw_footer(frame, app, footer);
    } else {
        let [
            activation,
            audio,
            stats,
            speaker,
            transcript,
            composer,
            notice,
            footer,
        ] = Layout::vertical([
            Constraint::Length(3),
            Constraint::Length(audio_height.min(content.height.saturating_sub(
                8 + speaker_height + composer_height + notice_height + research_height,
            ))),
            Constraint::Length(1),
            Constraint::Length(speaker_height),
            Constraint::Min(3 + research_height),
            Constraint::Length(composer_height),
            Constraint::Length(notice_height),
            Constraint::Length(1),
        ])
        .areas(content);
        draw_activation(frame, app, now, activation, false);
        draw_audio(frame, app, audio);
        draw_stats(frame, app, now, stats);
        draw_speaker(frame, app, speaker);
        draw_transcript(frame, app, transcript);
        app.new_session_button = app.composer.draw(frame, composer, app.text_ready);
        draw_notice(frame, app, notice);
        draw_footer(frame, app, footer);
    }
    if let Some(panel) = &app.weather
        && panel.visible
    {
        app.transcript_area = Rect::ZERO;
        crate::weather::draw(frame, panel, app);
    }
    if let Some(panel) = &app.calendar
        && panel.visible
    {
        app.transcript_area = Rect::ZERO;
        crate::calendar::draw(frame, panel, now, app);
    }
    if let Some(panel) = &app.ntfy
        && panel.visible
    {
        app.transcript_area = Rect::ZERO;
        crate::ntfy::draw(frame, panel, app);
    }
}

/// Render a single line clipped to the supplied row and horizontal bounds.
pub(crate) fn line_at(frame: &mut Frame, line: Line<'_>, area: Rect, y: u16) {
    if y < area.height {
        frame.render_widget(
            Paragraph::new(line),
            Rect::new(area.x, area.y + y, area.width, 1),
        );
    }
}

/// Shrink a rectangle while keeping it valid in narrow terminals.
fn inset(area: Rect, horizontal: u16, vertical: u16) -> Rect {
    area.inner(ratatui::layout::Margin::new(horizontal, vertical))
}

/// Render a section heading and return the remaining inner area.
fn section(frame: &mut Frame, area: Rect, title: &str, accent: Color) -> Rect {
    line_at(frame, Line::from(title).fg(accent).bold(), area, 0);
    Rect::new(
        area.x,
        area.y + u16::from(area.height > 0),
        area.width,
        area.height.saturating_sub(1),
    )
}

/// Fill a background and return the area available for content.
fn surface(frame: &mut Frame, area: Rect, background: Color) -> Rect {
    frame.render_widget(Block::new().bg(background), area);
    inset(area, 1, 0)
}

mod audio;
mod status;
#[cfg(test)]
mod tests;
mod transcript;

use audio::draw_activation;
use audio::draw_audio;
pub(crate) use audio::draw_audio_strip;
use status::*;
use transcript::*;
