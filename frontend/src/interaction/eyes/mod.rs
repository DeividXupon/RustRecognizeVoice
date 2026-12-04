//! Drive live and preview eye animation from terminal layout and worker feedback.

mod animation;
mod captions;
mod listening;
mod motion;
mod render;
mod wake_meter;

use crate::{
    app::App,
    worker::{AnswerPhase, TranscriptionPhase, VoicePhase},
};
use animation::{Animation, Scene};

use anyhow::{Context, Result};
use ratatui::crossterm::{
    SynchronizedUpdate,
    event::{self, Event, KeyCode, KeyEventKind, KeyModifiers},
    style::force_color_output,
    terminal::window_size,
};
use std::time::{Duration, Instant};

const EYE_VIOLET: [u8; 3] = [139, 53, 255];

/// Interpolate a scalar for smooth visual transitions.
fn lerp(a: f32, b: f32, t: f32) -> f32 {
    a + (b - a) * t
}

/// Estimate the terminal cell aspect ratio for visually proportional eyes.
fn cell_aspect() -> f32 {
    window_size()
        .ok()
        .filter(|s| s.width > 0 && s.height > 0 && s.rows > 0 && s.columns > 0)
        .map(|s| {
            (f32::from(s.width) / f32::from(s.columns)) / (f32::from(s.height) / f32::from(s.rows))
        })
        .unwrap_or(0.5)
}

/// Open the standalone interactive expression preview and restore terminal state on exit.
pub fn run() -> Result<()> {
    let mut terminal = ratatui::try_init().context(crate::tr!(
        "Open the eyes view in an interactive terminal",
        "Abra os olhos em um terminal interativo"
    ))?;
    // Use the background colors to fill the eyes.
    force_color_output(true);
    let result = preview(&mut terminal);
    ratatui::restore();
    result
}

/// Process preview keys and render animation frames until the user exits.
fn preview(terminal: &mut ratatui::DefaultTerminal) -> Result<()> {
    let mut animation = animation::Animation::new(fastrand::Rng::new());
    let mut renderer = render::Renderer::new();
    let mut aspect = cell_aspect();
    let mut last = Instant::now();
    let interval = Duration::from_secs(2);
    let mut change_at = last + interval;
    let frame_time = Duration::from_secs_f64(1. / 60.);
    loop {
        let now = Instant::now();
        let scene = animation.advance((now - last).as_secs_f64() * 1000.);
        last = now;
        if now >= change_at {
            animation.change();
            change_at += interval;
            if change_at <= now {
                change_at = now + interval;
            }
        }
        std::io::stdout().sync_update(|_| {
            terminal
                .draw(|f| renderer.draw(f, &scene, aspect, None))
                .map(|_| ())
        })??;
        let deadline = now + frame_time;
        while event::poll(deadline.saturating_duration_since(Instant::now()))? {
            match event::read()? {
                Event::Key(k)
                    if k.kind == KeyEventKind::Press
                        && (matches!(k.code, KeyCode::Esc | KeyCode::Char('q' | 'Q'))
                            || k.code == KeyCode::Char('c')
                                && k.modifiers.contains(KeyModifiers::CONTROL)) =>
                {
                    return Ok(());
                }
                Event::Resize(_, _) => aspect = cell_aspect(),
                _ => {}
            }
            if Instant::now() >= deadline {
                break;
            }
        }
    }
}

// Only the continuation window keeps the eyes open between turns. Conversation memory can last for
// hours, and the microphone picks up noise even at rest.
/// Select the applicable live cue from the current turn and playback state.
fn live_expression(app: &App, now: Instant) -> Option<&str> {
    if app.error || app.stopped || app.microphone_recovering || app.last_detection.is_none() {
        return None;
    }
    if app.voice_audio_active() || app.voice_phase == VoicePhase::Playing {
        Some(app.voice_expression.as_deref().unwrap_or("friendly"))
    } else if app.answer_phase == AnswerPhase::Generating
        || app.speech_phase == TranscriptionPhase::Transcribing
        || matches!(
            app.voice_phase,
            VoicePhase::Generating | VoicePhase::Waiting
        )
    {
        Some("thoughtful")
    } else if app.speech_phase == TranscriptionPhase::Capturing || app.conversation_remaining > 0 {
        Some("curious")
    } else if app.confirming(now) {
        Some("neutral")
    } else {
        None
    }
}

/// Keep the renderer and animation clock alive across terminal redraws.
pub struct LiveEyes {
    animation: Animation,
    renderer: render::Renderer,
    wake_meter: wake_meter::WakeMeter,
    listening: listening::ListeningPlasma,
    captions: captions::Captions,
    aspect: f32,
    started: Instant,
    last: Instant,
    expression: Option<String>,
    transition: Option<(Instant, Scene)>,
    shown: Scene,
}

impl LiveEyes {
    /// Initialize rendering and the idle animation state.
    pub fn new() -> Self {
        force_color_output(true);
        let animation = Animation::new(fastrand::Rng::new());
        let shown = animation.asleep();
        let now = Instant::now();
        Self {
            animation,
            renderer: render::Renderer::new(),
            wake_meter: wake_meter::WakeMeter::default(),
            listening: listening::ListeningPlasma::default(),
            captions: captions::Captions::default(),
            aspect: cell_aspect(),
            started: now,
            last: now,
            expression: None,
            transition: None,
            shown,
        }
    }

    /// Return the redraw interval used by the active animation.
    pub fn frame_interval(&self) -> Duration {
        if self.expression.is_none() && self.transition.is_none() && !self.wake_meter.is_animating()
        {
            Duration::from_millis(50)
        } else {
            Duration::from_secs_f64(1. / 60.)
        }
    }

    /// Update viewport-dependent rendering state when the terminal dimensions change.
    pub fn resize(&mut self) {
        self.aspect = cell_aspect();
    }

    /// Advance live animation from the latest dashboard state and monotonic time.
    fn update(&mut self, app: &App, now: Instant) {
        let expression = live_expression(app, now);
        if expression != self.expression.as_deref() {
            if let Some(tag) = expression {
                self.animation.set_live_expression(tag);
            }
            self.transition = Some((now, self.shown.clone()));
            self.expression = expression.map(str::to_owned);
        }
        let dt = now.saturating_duration_since(self.last).as_secs_f64() * 1000.;
        self.last = now;
        let target = if expression.is_some() {
            self.animation.advance(dt)
        } else {
            self.animation.asleep()
        };
        self.shown = if let Some((start, from)) = &self.transition {
            let duration = if expression.is_some() {
                self.animation.entry_seconds()
            } else {
                0.72
            };
            let t = now.duration_since(*start).as_secs_f32() / duration;
            if t < 1. {
                from.blend(&target, motion::smooth(t))
            } else {
                self.transition = None;
                target
            }
        } else {
            target
        };
    }

    /// Paint the eye scene, wake meter, and feedback for the current input or output.
    pub fn draw(&mut self, frame: &mut ratatui::Frame, app: &App, now: Instant) {
        self.update(app, now);
        self.listening
            .update(app.detections, app.capture_level(), now);
        let audio = if self.expression.is_some() && app.voice_audio_active() {
            Some(render::AudioOverlay::Playback(render::VoiceWave {
                levels: &app.voice_level_history,
                time: now.duration_since(self.started).as_secs_f64(),
            }))
        } else {
            self.listening
                .is_active()
                .then_some(render::AudioOverlay::Capture(&self.listening))
        };
        self.renderer.draw(frame, &self.shown, self.aspect, audio);
        if app.listening && app.model_loaded {
            let ratio = f64::from(app.peak_wake_score(now).unwrap_or_default()) / app.threshold();
            render::draw_wake_meter(frame, self.wake_meter.update(ratio, now));
        } else {
            self.wake_meter = wake_meter::WakeMeter::default();
        }
        self.captions.draw(frame, app, now);
        let notice = if app.microphone_recovering {
            Some(app.microphone_message.as_str())
        } else if app.listening && !app.model_loaded {
            Some(if app.detail.is_empty() {
                crate::tr!(
                    "Wake-word model unavailable. Press Tab for the dashboard.",
                    "Modelo de ativação indisponível. Tab abre o painel."
                )
            } else {
                &app.detail
            })
        } else if app.transcription_enabled
            && !app.speech_ready
            && app.speech_phase == TranscriptionPhase::Error
        {
            Some(app.speech_message.as_str())
        } else {
            None
        };
        if let Some(text) = notice {
            use ratatui::{
                layout::Rect,
                style::Stylize,
                widgets::{Paragraph, Wrap},
            };
            let area = frame.area();
            let height = area.height.min(2);
            frame.render_widget(
                Paragraph::new(text)
                    .fg(crate::ui::MUTED)
                    .centered()
                    .wrap(Wrap { trim: true }),
                Rect::new(area.x, area.bottom() - height, area.width, height),
            );
        }
    }
}

#[cfg(test)]
mod live_tests;
