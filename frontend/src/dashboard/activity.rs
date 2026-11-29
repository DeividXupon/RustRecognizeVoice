//! Project terminal state into a bounded session transcript for web clients.
use crate::{
    app::App,
    worker::{AnswerPhase, TranscriptionPhase, VoicePhase},
};
use serde::Serialize;
use std::{
    collections::VecDeque,
    time::{Duration, Instant},
};

/// Text shared for an ordinary conversation turn.
#[derive(Default, PartialEq, Serialize)]
struct Turn {
    #[serde(skip)]
    id: u64,
    user: String,
    assistant: String,
}

/// Snapshot returned on every SSE reconnect.
#[derive(Serialize)]
pub(super) struct Activity {
    /// One rounded peak in dBFS per second. Missing input produces a gap in the chart.
    levels: VecDeque<Option<i16>>,
    #[serde(skip)]
    sample_started: Instant,
    #[serde(skip)]
    sample_peak: Option<i16>,
    phase: &'static str,
    service: String,
    failure: String,
    turns: Vec<Turn>,
    pub(super) apply: &'static str,
    #[serde(rename = "session_id")]
    session: String,
    #[serde(skip)]
    hidden_turn: Option<u64>,
    #[serde(skip)]
    reset_seen: Option<std::time::Instant>,
    #[serde(skip)]
    context_active: bool,
}

impl Default for Activity {
    fn default() -> Self {
        Self {
            levels: VecDeque::with_capacity(12),
            sample_started: Instant::now(),
            sample_peak: None,
            phase: "starting",
            service: String::new(),
            failure: String::new(),
            turns: Vec::new(),
            apply: "idle",
            session: String::new(),
            hidden_turn: None,
            reset_seen: None,
            context_active: false,
        }
    }
}

impl Activity {
    /// Preserve the last actionable failure without publishing raw exception details.
    pub(super) fn observe(&mut self, app: &App, now: Instant) {
        if app.listening && app.level_db.is_finite() {
            self.sample_peak = self.sample_peak.max(Some(app.level_db.round() as i16));
        }
        if now.duration_since(self.sample_started) >= Duration::from_secs(1) {
            if self.levels.len() == 12 {
                self.levels.pop_front();
            }
            self.levels.push_back(self.sample_peak.take());
            self.sample_started = now;
        }
        let (phase, service) = if app.error {
            ("error", "Xupon")
        } else if app.voice_phase == VoicePhase::Playing {
            ("speaking", "ElevenLabs")
        } else if matches!(
            app.voice_phase,
            VoicePhase::Generating | VoicePhase::Waiting
        ) {
            ("processing", "ElevenLabs")
        } else if app.answer_phase == AnswerPhase::Generating {
            ("processing", "Gemini")
        } else if app.speech_phase == TranscriptionPhase::Transcribing {
            ("processing", app.speech_provider.as_str())
        } else if app.speech_phase == TranscriptionPhase::Capturing {
            ("capturing", app.speech_provider.as_str())
        } else if app.listening {
            ("listening", "Xupon")
        } else {
            ("starting", "Xupon")
        };
        self.phase = phase;
        self.service = service.into();
        let failure = if app.error {
            crate::tr!(
                "Check the microphone, detector model and worker log.",
                "Confira o microfone, o modelo de ativação e o log do processo de voz."
            )
        } else if app.voice_phase == VoicePhase::Error {
            crate::tr!(
                "Check the ElevenLabs key and voice ID.",
                "Confira a chave e o ID da voz ElevenLabs."
            )
        } else if app.answer_phase == AnswerPhase::Error {
            crate::tr!(
                "Check the Google project and account permissions.",
                "Confira o projeto Google e as permissões da conta."
            )
        } else if app.speech_phase == TranscriptionPhase::Error {
            crate::tr!(
                "Check the credentials for the selected transcription service.",
                "Confira as credenciais do serviço de transcrição selecionado."
            )
        } else {
            ""
        };
        if !failure.is_empty() {
            self.failure = failure.into();
        }
        if self.session != app.context_session_id {
            if !self.session.is_empty() {
                self.turns.clear();
            }
            self.session.clone_from(&app.context_session_id);
        }
        if (app.context_reset_at.is_some() && app.context_reset_at != self.reset_seen)
            || (self.context_active && !app.context_active)
        {
            self.turns.clear();
            self.hidden_turn = Some(app.detections);
        }
        self.reset_seen = app.context_reset_at;
        self.context_active = app.context_active;
        if app.verifying_secret || !app.registration.is_empty() {
            self.hidden_turn = Some(app.detections);
            self.turns.retain(|turn| turn.id != app.detections);
        }
        if self.hidden_turn == Some(app.detections)
            || (app.transcript.is_empty() && app.answer_text.is_empty())
        {
            return;
        }
        if self.turns.last().is_none_or(|t| t.id != app.detections) {
            if self.turns.len() == 100 {
                self.turns.remove(0);
            }
            self.turns.push(Turn {
                id: app.detections,
                ..Default::default()
            });
        }
        if let Some(turn) = self.turns.last_mut() {
            turn.user.clone_from(&app.transcript);
            turn.assistant.clone_from(&app.answer_text);
        }
    }

    /// Defer configuration changes until capture, generation and playback are idle.
    pub(super) fn busy(app: &App) -> bool {
        !app.error
            && (app.speech_busy()
                || app.answer_phase == AnswerPhase::Generating
                || matches!(
                    app.voice_phase,
                    VoicePhase::Generating | VoicePhase::Playing | VoicePhase::Waiting
                ))
    }
}
