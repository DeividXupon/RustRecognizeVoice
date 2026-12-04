//! Hold the terminal session state and expose commands appropriate for the active mode.

use super::history::TranscriptHistory;
use crate::{
    cli::Args,
    worker::{
        AnswerPhase, ReplyTiming, ResearchPhase, ResearchSource, SpeakerPhase, TranscriptionPhase,
        VoicePhase, WorkerCommand, WorkerEvent,
    },
};
use ratatui::layout::Rect;
use std::collections::VecDeque;
use std::time::{Duration, Instant};

const AUDIO_HISTORY_SIZE: usize = 100;
// Hold a short score peak so a near miss is visible between microphone frames.
const WAKE_SCORE_WINDOW: Duration = Duration::from_secs(1);

/// Dashboard state derived from worker events, user input and monotonic presentation timers.
pub struct App {
    pub dashboard_url: String,
    pub registration: String,
    pub verifying_secret: bool,
    pub ntfy: Option<crate::ntfy::Panel>,
    ntfy_sequence: u64,
    pub calendar: Option<crate::calendar::CalendarPanel>,
    calendar_view_sequence: u64,
    pub weather: Option<crate::weather::WeatherPanel>,
    pub stopped: bool,
    pub word: String,
    pub demo: bool,
    pub text_only: bool,
    pub text_ready: bool,
    pub typed_turn: bool,
    pub composer: super::composer::Composer,
    pub new_session_button: Rect,
    pub device: String,
    pub listening: bool,
    pub microphone_recovering: bool,
    pub microphone_message: String,
    microphone_recovery_started: Option<Instant>,
    pub model_loaded: bool,
    pub detail: String,
    pub error: bool,
    pub error_dialog: Option<super::error_dialog::ErrorDialog>,
    pub level_db: f32,
    pub level_history: VecDeque<f32>,
    pub score: Option<f32>,
    recent_wake_scores: VecDeque<(Instant, f32)>,
    pub detections: u64,
    pub last_detection: Option<Instant>,
    pub transcription_enabled: bool,
    pub speech_ready: bool,
    pub speech_project: Option<String>,
    pub speech_provider: String,
    pub speech_model: Option<String>,
    pub speech_phase: TranscriptionPhase,
    pub speech_message: String,
    pub transcript: String,
    pub transcript_scroll: usize,
    pub transcript_scroll_limit: usize,
    pub transcript_area: Rect,
    pub reviewing_transcript: bool,
    pub history: TranscriptHistory,
    pub speech_elapsed_ms: u64,
    pub speech_silence_ms: u64,
    pub answer_enabled: bool,
    pub answer_phase: AnswerPhase,
    pub answer_text: String,
    pub answer_message: String,
    pub answer_scroll_pending: bool,
    pub research_phase: Option<ResearchPhase>,
    pub research_query: String,
    pub research_message: String,
    pub research_sources: Vec<ResearchSource>,
    pub voice_enabled: bool,
    pub voice_phase: VoicePhase,
    pub voice_message: String,
    pub voice_expression: Option<String>,
    pub voice_level_db: f32,
    pub voice_level_history: VecDeque<f32>,
    pub reply_timing: Option<ReplyTiming>,
    last_voice_level: Option<Instant>,
    pub speaker_phase: SpeakerPhase,
    pub speaker_id: String,
    pub speaker_message: String,
    pub streaming: bool,
    pub barge_in: bool,
    pub output_device: String,
    pub conversation_remaining: u16,
    pub context_session_id: String,
    pub context_remaining_seconds: u64,
    pub context_turns: u64,
    pub context_active: bool,
    pub context_was_active: bool,
    pub context_message: String,
    pub context_reset_at: Option<Instant>,
    last_reset_session_id: String,
    answer_started: Option<Instant>,
    research_started: Option<Instant>,
    pending_waiting_beep: Option<String>,
    pub last_chime_reason: Option<String>,
    last_waiting_beep: Option<Instant>,
    farewell_started: bool,
    pub error_notice_started: bool,
    error_notice_previous_phase: VoicePhase,
    started: Instant,
    voice_preparation_started: Option<Instant>,
    last_frame: Option<Instant>,
    threshold: f64,
    confirm_frames: u8,
    confirmation_progress: u8,
}

impl App {
    /// Initialize the visible session with launch settings and an empty event history.
    pub fn new(args: &Args) -> Self {
        Self {
            dashboard_url: String::new(),
            registration: String::new(),
            verifying_secret: false,
            ntfy: None,
            ntfy_sequence: 0,
            calendar: None,
            calendar_view_sequence: 0,
            weather: None,
            stopped: false,
            word: args.word.clone(),
            demo: args.demo,
            text_only: args.text_only,
            text_ready: false,
            typed_turn: false,
            composer: super::composer::Composer::new(args.text_only),
            new_session_button: Rect::ZERO,
            device: "—".into(),
            listening: false,
            microphone_recovering: false,
            microphone_message: String::new(),
            microphone_recovery_started: None,
            model_loaded: false,
            error: false,
            error_dialog: None,
            detail: if args.text_only {
                crate::tr!("Preparing replies…", "Preparando respostas…")
            } else if args.demo {
                crate::tr!(
                    "Demo mode keeps the microphone closed. Use --pipeline to enable voice.",
                    "O microfone fica fechado na demonstração. Use --pipeline para ativar a voz."
                )
            } else {
                crate::tr!(
                    "Starting audio and detector…",
                    "Iniciando áudio e detector…"
                )
            }
            .into(),
            level_db: -90.0,
            level_history: VecDeque::with_capacity(AUDIO_HISTORY_SIZE),
            score: None,
            recent_wake_scores: VecDeque::new(),
            detections: 0,
            last_detection: None,
            transcription_enabled: !args.no_transcription && !args.text_only,
            speech_ready: false,
            speech_project: None,
            speech_provider: "STT".into(),
            speech_model: None,
            speech_phase: TranscriptionPhase::Idle,
            speech_message: if args.text_only {
                String::new()
            } else {
                crate::tr!("Preparing speech recognition…", "Preparando transcrição…").into()
            },
            transcript: String::new(),
            transcript_scroll: 0,
            transcript_scroll_limit: 0,
            transcript_area: Rect::ZERO,
            reviewing_transcript: false,
            history: TranscriptHistory::default(),
            speech_elapsed_ms: 0,
            speech_silence_ms: 0,
            answer_enabled: !args.no_answer && !args.no_transcription && !args.demo,
            answer_phase: AnswerPhase::Idle,
            answer_text: String::new(),
            answer_message: String::new(),
            answer_scroll_pending: false,
            research_phase: None,
            research_query: String::new(),
            research_message: String::new(),
            research_sources: Vec::new(),
            answer_started: None,
            research_started: None,
            voice_enabled: !args.no_voice
                && !args.text_only
                && !args.no_answer
                && !args.no_transcription
                && !args.demo,
            voice_phase: VoicePhase::Idle,
            voice_message: String::new(),
            voice_expression: None,
            voice_level_db: -90.0,
            voice_level_history: VecDeque::with_capacity(AUDIO_HISTORY_SIZE),
            reply_timing: None,
            last_voice_level: None,
            speaker_phase: SpeakerPhase::Idle,
            speaker_id: String::new(),
            speaker_message: String::new(),
            streaming: false,
            barge_in: false,
            output_device: String::new(),
            conversation_remaining: 0,
            context_session_id: String::new(),
            context_remaining_seconds: 0,
            context_turns: 0,
            context_active: false,
            context_was_active: false,
            context_message: String::new(),
            context_reset_at: None,
            last_reset_session_id: String::new(),
            pending_waiting_beep: None,
            last_chime_reason: None,
            last_waiting_beep: None,
            farewell_started: false,
            error_notice_started: false,
            error_notice_previous_phase: VoicePhase::Idle,
            last_frame: None,
            started: Instant::now(),
            voice_preparation_started: None,
            threshold: args.threshold,
            confirm_frames: args.confirm_frames,
            confirmation_progress: 0,
        }
    }

    /// Indicate whether a speech turn is still active for input handling.
    pub fn speech_busy(&self) -> bool {
        matches!(
            self.speech_phase,
            TranscriptionPhase::Capturing | TranscriptionPhase::Transcribing
        )
    }

    /// Make the composer available on the conversation screen outside private voice prompts.
    pub fn can_compose(&self) -> bool {
        self.answer_enabled
            && !self.error
            && self.registration.is_empty()
            && !self.ntfy.as_ref().is_some_and(|panel| panel.visible)
            && !self.calendar.as_ref().is_some_and(|panel| panel.visible)
            && !self.weather.as_ref().is_some_and(|panel| panel.visible)
    }

    /// Indicate whether a voice or local cue currently owns audible output.
    pub fn voice_audio_active(&self) -> bool {
        self.last_voice_level.is_some()
    }

    /// Return the latest microphone RMS in dBFS for the active spoken turn.
    pub fn capture_level(&self) -> Option<(Instant, f32)> {
        let started = self.last_detection?;
        let sampled = self.last_frame?;
        (self.speech_phase == TranscriptionPhase::Capturing
            && self.listening
            && !self.error
            && !self.stopped
            && !self.microphone_recovering
            && !self.voice_audio_active()
            && self.voice_phase != VoicePhase::Playing
            && sampled > started)
            .then_some((sampled, self.level_db))
    }

    /// Clear stale output level and expression when playback stops.
    fn reset_voice_meter(&mut self) {
        self.voice_expression = None;
        self.last_voice_level = None;
        self.reply_timing = None;
        self.voice_level_db = -90.0;
        self.voice_level_history.clear();
    }

    /// Consume a pending listening cue only while its request still owns the turn.
    pub fn take_waiting_beep(&mut self, now: Instant) -> Option<String> {
        let reason = self.pending_waiting_beep.take()?;
        if self.error
            || self.stopped
            || self.demo
            || self.speech_phase != TranscriptionPhase::Capturing
            || self
                .last_waiting_beep
                .is_some_and(|last| now.duration_since(last) < Duration::from_millis(3500))
        {
            return None;
        }
        // Debounce events that reach the terminal together after buffering in the pipe.
        self.last_waiting_beep = Some(now);
        Some(reason)
    }

    /// Return the effective detector threshold shown in the terminal.
    pub fn threshold(&self) -> f64 {
        self.threshold
    }

    /// Return the highest detector score received in the past second.
    pub fn peak_wake_score(&self, now: Instant) -> Option<f32> {
        self.recent_wake_scores
            .iter()
            .rev()
            .take_while(|(at, _)| now.saturating_duration_since(*at) < WAKE_SCORE_WINDOW)
            .map(|(_, score)| *score)
            .reduce(f32::max)
    }

    /// Return the configured consecutive-frame requirement.
    pub fn confirm_frames(&self) -> u8 {
        self.confirm_frames
    }

    /// Return the number of consecutive qualifying frames currently shown.
    pub fn confirmation_progress(&self) -> u8 {
        self.confirmation_progress
    }

    /// Apply an interactive sensitivity change and construct the corresponding worker command.
    pub fn adjust_threshold(&mut self, increase: bool) -> Option<WorkerCommand> {
        if self.error {
            return None;
        }
        if self.demo {
            let candidate = if increase {
                (self.threshold + 0.01).min(1.0)
            } else {
                (self.threshold - 0.01).max(0.01).min(self.threshold)
            };
            self.threshold = (candidate * 1_000_000.).round() / 1_000_000.;
            return None;
        }
        Some(WorkerCommand::AdjustThreshold { increase })
    }
}

mod events;
mod lifecycle;
mod panels;
mod playback;
mod reports;
#[cfg(test)]
mod tests;
