//! Advance dashboard timers, turn ownership and local simulation.

use super::*;
use crate::interaction::history::TranscriptTurn;
use ratatui::crossterm::event::KeyCode;

impl App {
    /// Open a recoverable dialog with the current problem's explanation.
    pub(super) fn show_error(&mut self, message: &str) {
        if let Some(dialog) = crate::interaction::error_dialog::ErrorDialog::new(message) {
            self.error_dialog = Some(dialog);
        }
    }

    /// Surface a worker failure and release presentation state that depended on it.
    pub fn fail(&mut self, message: String) {
        self.show_error(&message);
        self.error = true;
        self.composer.focused = false;
        self.listening = false;
        self.score = None;
        self.recent_wake_scores.clear();
        self.level_db = -90.0;
        self.level_history.clear();
        self.reset_voice_meter();
        self.detail = message;
        self.interrupt_research();
        if self.speaker_phase == SpeakerPhase::Identifying {
            self.speaker_phase = SpeakerPhase::Error;
            self.speaker_id.clear();
            self.speaker_message = crate::tr!(
                "Speaker identification stopped when the detector exited.",
                "Identificação interrompida pelo encerramento do detector."
            )
            .into();
        }
        if matches!(
            self.voice_phase,
            VoicePhase::Generating | VoicePhase::Waiting | VoicePhase::Playing
        ) {
            self.voice_phase = VoicePhase::Error;
            self.voice_message = crate::tr!(
                "Speech stopped when the detector exited.",
                "Voz interrompida pelo encerramento do detector."
            )
            .into();
        }
        if self.answer_phase == AnswerPhase::Generating {
            self.answer_phase = AnswerPhase::Error;
            self.answer_message = crate::tr!(
                "Reply stopped when the detector exited.",
                "Resposta interrompida pelo encerramento do detector."
            )
            .into();
            self.answer_started = None;
            self.answer_scroll_pending = true;
        }
        if self.speech_busy() {
            self.speech_phase = TranscriptionPhase::Error;
            self.speech_message = crate::tr!(
                "Capture interrupted. The command did not finish.",
                "Captura interrompida; o comando não foi concluído."
            )
            .into();
        }
    }

    /// Advance time-driven presentation state using the supplied monotonic instant.
    pub fn tick(&mut self, now: Instant) {
        if self
            .context_reset_at
            .is_some_and(|at| now.saturating_duration_since(at) >= Duration::from_secs(8))
        {
            self.context_reset_at = None;
        }
        if self.demo || self.error {
            return;
        }
        if self
            .last_voice_level
            .is_some_and(|last| now.duration_since(last) >= Duration::from_millis(500))
        {
            self.reset_voice_meter();
        }
        if self.answer_started.is_some_and(|start| {
            let (since, timeout) = self
                .research_started
                .map_or((start, 60), |research| (research, 180));
            now.duration_since(since) >= Duration::from_secs(timeout)
        }) {
            self.answer_phase = AnswerPhase::Error;
            let message = if self.research_started.is_some() {
                crate::tr!(
                    "The research reply took too long. Wake Xupon to try again.",
                    "A resposta com pesquisa demorou para concluir. Tente outra ativação."
                )
            } else {
                crate::tr!(
                    "The reply took too long. Wake Xupon to try again.",
                    "A resposta demorou. Tente outra ativação."
                )
            };
            self.show_error(message);
            self.answer_message = message.into();
            self.interrupt_research();
            self.reset_voice_meter();
            if matches!(
                self.voice_phase,
                VoicePhase::Generating | VoicePhase::Waiting
            ) {
                self.voice_phase = VoicePhase::Cancelled;
            }
            self.answer_started = None;
            self.answer_scroll_pending = true;
        }
        if self.text_only {
            return;
        }
        if let Some(started) = self.microphone_recovery_started {
            if now.duration_since(started) > Duration::from_secs(15) {
                self.fail(crate::tr!("The microphone did not reconnect within 15 s. Check the input and restart.", "A reconexão do microfone não respondeu em 15 s. Verifique a entrada e reinicie.").into());
            }
            return;
        }
        if let Some(last) = self.last_frame {
            if now.duration_since(last) > Duration::from_secs(5) {
                self.fail(
                    crate::tr!(
                        "The microphone stopped sending audio. Check the input and restart.",
                        "O microfone parou de enviar áudio. Verifique a entrada e reinicie."
                    )
                    .into(),
                );
            }
        } else if let Some(started) = self.voice_preparation_started {
            // The engine install, shared install lock and model download may each take minutes.
            if now.duration_since(started) >= Duration::from_secs(30 * 60) {
                self.fail(
                    crate::tr!(
                        "Voice preparation timed out. Check Activity and restart.",
                        "A preparação da voz demorou demais. Confira Atividade e reinicie."
                    )
                    .into(),
                );
            }
        } else if now.duration_since(self.started) > Duration::from_secs(60) {
            self.fail(
                crate::tr!(
                    "Detector failed to start within 60 s. Check the dashboard and restart.",
                    "O detector não iniciou em 60 s. Consulte o painel e reinicie."
                )
                .into(),
            );
        }
    }

    /// Reset per-turn state when a newer worker turn starts.
    pub(super) fn begin_turn(&mut self, id: u64, now: Instant) {
        self.archive_turn();
        self.clear_turn();
        self.detections = id;
        self.last_detection = Some(now);
        if self.transcription_enabled && self.speech_ready && !self.demo {
            self.speech_phase = TranscriptionPhase::Capturing;
            self.speech_message.clear();
            self.transcript.clear();
            self.speech_elapsed_ms = 0;
            self.speech_silence_ms = 0;
        }
    }

    /// Drop feedback belonging to the retired turn while preserving device and readiness state.
    fn clear_turn(&mut self) {
        self.ntfy = None;
        self.reset_voice_meter();
        self.research_started = None;
        self.research_phase = None;
        self.research_query.clear();
        self.research_message.clear();
        self.research_sources.clear();
        self.speaker_phase = SpeakerPhase::Idle;
        self.speaker_id.clear();
        self.speaker_message.clear();
        self.voice_phase = VoicePhase::Idle;
        self.voice_message.clear();
        self.answer_phase = AnswerPhase::Idle;
        self.answer_text.clear();
        self.answer_message.clear();
        self.answer_started = None;
        self.answer_scroll_pending = false;
        self.pending_waiting_beep = None;
        self.last_chime_reason = None;
        self.farewell_started = false;
        self.error_notice_started = false;
        self.error_notice_previous_phase = VoicePhase::Idle;
        self.conversation_remaining = 0;
        self.confirmation_progress = 0;
    }

    /// Clear the visible conversation after the worker acknowledges that its context was retired.
    pub(super) fn clear_session(&mut self, now: Instant) {
        self.clear_turn();
        self.typed_turn = false;
        self.last_detection = None;
        self.speech_phase = TranscriptionPhase::Idle;
        self.speech_message.clear();
        self.transcript.clear();
        self.speech_elapsed_ms = 0;
        self.speech_silence_ms = 0;
        self.history = TranscriptHistory::default();
        self.transcript_scroll = 0;
        self.transcript_scroll_limit = 0;
        self.reviewing_transcript = false;
        self.composer.clear();
        self.calendar = None;
        self.weather = None;
        self.registration.clear();
        self.verifying_secret = false;
        self.context_session_id.clear();
        self.context_remaining_seconds = 0;
        self.context_turns = 0;
        self.context_active = false;
        self.context_was_active = false;
        self.context_reset_at = Some(now);
    }

    /// Preserve the displayed final input and reply, excluding uncommitted speech partials.
    fn archive_turn(&mut self) {
        if self.speech_phase == TranscriptionPhase::Done && !self.transcript.trim().is_empty() {
            self.history.push(TranscriptTurn {
                question: std::mem::take(&mut self.transcript),
                answer: std::mem::take(&mut self.answer_text),
                answer_phase: self.answer_phase,
                answer_message: std::mem::take(&mut self.answer_message),
                research_message: if matches!(
                    self.research_phase,
                    Some(ResearchPhase::Done | ResearchPhase::Error)
                ) {
                    std::mem::take(&mut self.research_message)
                } else {
                    String::new()
                },
                sources: std::mem::take(&mut self.research_sources),
            });
        }
    }

    /// Restart a worker generation while retaining the terminal session's transcript and position.
    pub fn reset_worker(&mut self, args: &Args) {
        self.archive_turn();
        let mut next = Self::new(args);
        next.dashboard_url = std::mem::take(&mut self.dashboard_url);
        next.history = std::mem::take(&mut self.history);
        next.transcript_scroll = self.transcript_scroll;
        next.reviewing_transcript = self.reviewing_transcript;
        *self = next;
    }

    /// Move within the session transcript and keep the position during incoming updates.
    pub fn scroll_transcript(&mut self, key: KeyCode) {
        let page = usize::from(self.transcript_area.height.saturating_sub(1).max(1));
        let position = self.transcript_scroll;
        self.transcript_scroll = match key {
            KeyCode::Up => position.saturating_sub(1),
            KeyCode::Down => position.saturating_add(1),
            KeyCode::PageUp => position.saturating_sub(page),
            KeyCode::PageDown => position.saturating_add(page),
            KeyCode::Home => 0,
            KeyCode::End => self.transcript_scroll_limit,
            _ => return,
        }
        .min(self.transcript_scroll_limit);
        self.reviewing_transcript = self.transcript_scroll < self.transcript_scroll_limit;
        self.answer_scroll_pending = false;
    }

    /// Mark in-flight research as interrupted when its owning turn ends.
    pub(super) fn interrupt_research(&mut self) {
        if self.research_phase == Some(ResearchPhase::Searching) {
            self.research_phase = Some(ResearchPhase::Error);
            self.research_message =
                crate::tr!("Research interrupted.", "Pesquisa interrompida.").into();
        }
    }

    /// Advance the offline detector demonstration without a live worker.
    pub fn simulate(&mut self, now: Instant) {
        if self.demo {
            self.begin_turn(self.detections + 1, now);
        }
    }

    /// Report the active wake-confirmation state for the dashboard.
    pub fn confirming(&self, now: Instant) -> bool {
        !self.error
            && self
                .last_detection
                .is_some_and(|last| now.duration_since(last) < Duration::from_millis(1500))
    }
}
