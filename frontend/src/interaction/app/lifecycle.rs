//! Advance dashboard timers, turn ownership and local simulation.

use super::*;

impl App {
    /// Surface a worker failure and release presentation state that depended on it.
    pub fn fail(&mut self, message: String) {
        self.error = true;
        self.listening = false;
        self.score = None;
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
        if let Some(c) = &mut self.collection {
            c.recording_since = None;
            c.playing = None;
            c.ready = false;
            c.pending = false;
            c.saving = false;
            c.play_after_save = None;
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
            self.answer_message =
                if self.research_tool == "play_tv" && self.research_started.is_some() {
                    crate::tr!(
                        "Play TV took too long. Check the game on the PC.",
                        "Play TV demorou para concluir. Confira o estado do jogo no PC."
                    )
                } else if self.research_started.is_some() {
                    crate::tr!(
                        "The research reply took too long. Wake Xupon to try again.",
                        "A resposta com pesquisa demorou para concluir. Tente outra ativação."
                    )
                } else {
                    crate::tr!(
                        "The reply took too long. Wake Xupon to try again.",
                        "A resposta demorou. Tente outra ativação."
                    )
                }
                .into();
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
        if let Some(c) = &self.collection {
            // Idle time is expected in collection mode. The backend monitors capture health.
            if !c.ready && now.duration_since(self.started) > Duration::from_secs(30) {
                self.fail(
                    crate::tr!(
                        "Collector failed to start. Check logs/worker.log.",
                        "O coletor não iniciou. Consulte logs/worker.log."
                    )
                    .into(),
                );
            }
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
        } else if now.duration_since(self.started) > Duration::from_secs(60) {
            self.fail(
                crate::tr!(
                    "Detector failed to start within 60 s. Check logs/worker.log and restart.",
                    "O detector não iniciou em 60 s. Consulte logs/worker.log e reinicie."
                )
                .into(),
            );
        }
    }

    /// Reset per-turn state when a newer worker turn starts.
    pub(super) fn begin_turn(&mut self, id: u64, now: Instant) {
        // Clear the previous registration display because another person may be speaking.
        self.ntfy = None;
        self.reset_voice_meter();
        self.research_started = None;
        self.research_phase = None;
        self.research_tool.clear();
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
        self.detections = id;
        self.farewell_started = false;
        self.error_notice_started = false;
        self.error_notice_previous_phase = VoicePhase::Idle;
        self.conversation_remaining = 0;
        self.confirmation_progress = 0;
        self.last_detection = Some(now);
        if self.transcription_enabled && self.speech_ready && !self.demo {
            self.speech_phase = TranscriptionPhase::Capturing;
            self.speech_message.clear();
            self.transcript.clear();
            self.transcript_scroll = 0;
            self.speech_elapsed_ms = 0;
            self.speech_silence_ms = 0;
        }
    }

    /// Mark in-flight research as interrupted when its owning turn ends.
    pub(super) fn interrupt_research(&mut self) {
        if self.research_phase == Some(ResearchPhase::Searching) {
            self.research_phase = Some(ResearchPhase::Error);
            self.research_message = if self.research_tool == "play_tv" {
                crate::tr!(
                    "Play TV interrupted. Check the game on the PC.",
                    "Play TV interrompido. Confira o estado do jogo no PC."
                )
            } else {
                crate::tr!("Research interrupted.", "Pesquisa interrompida.")
            }
            .into();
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
