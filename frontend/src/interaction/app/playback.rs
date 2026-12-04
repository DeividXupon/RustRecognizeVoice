//! Apply turn-scoped speech, reply and research progress to the dashboard.

use super::*;

impl App {
    /// Associate the acknowledged farewell with its owning turn.
    pub(super) fn on_farewell_started(&mut self, id: u64, message: String) {
        if id == self.detections
            && self.streaming
            && self.voice_enabled
            && !self.stopped
            && !self.microphone_recovering
            && !self.farewell_started
            && self.conversation_remaining == 0
            && self.answer_phase == AnswerPhase::Done
            && self.voice_phase == VoicePhase::Done
        {
            self.farewell_started = true;
            self.voice_phase = VoicePhase::Playing;
            self.voice_message = message;
        }
    }

    /// Update voice phase and clear obsolete playback state on completion.
    pub(super) fn on_voice(&mut self, id: u64, phase: VoicePhase, message: String) {
        if id != self.detections
            || !self.voice_enabled
            || !matches!(
                self.answer_phase,
                AnswerPhase::Generating | AnswerPhase::Done
            )
            || (!self.streaming
                && matches!(phase, VoicePhase::Playing | VoicePhase::Done)
                && self.answer_phase != AnswerPhase::Done)
        {
            return;
        }
        // Terminal and cancelled events cannot transition back to speaking.
        if matches!(
            self.voice_phase,
            VoicePhase::Done | VoicePhase::Cancelled | VoicePhase::Error
        ) {
            return;
        }
        self.voice_phase = phase;
        if phase == VoicePhase::Error {
            self.show_error(&message);
            self.answer_scroll_pending = true;
        }
        self.voice_message = message;
        if !matches!(phase, VoicePhase::Waiting | VoicePhase::Playing) {
            self.reset_voice_meter();
        }
    }

    /// Apply the audible level and expression only to a relevant playback turn.
    pub(super) fn on_voice_level(
        &mut self,
        expression: Option<String>,
        reply_timing: Option<ReplyTiming>,
        id: u64,
        level_db: f32,
        playing: bool,
        now: Instant,
    ) {
        if id != self.detections {
            return;
        }
        if !playing {
            self.reset_voice_meter();
            return;
        }
        if !self.voice_enabled
            || self.stopped
            || self.microphone_recovering
            || !((self.error_notice_started && self.voice_phase == VoicePhase::Waiting)
                || (self.streaming && self.speech_phase == TranscriptionPhase::Capturing)
                || (matches!(self.voice_phase, VoicePhase::Waiting | VoicePhase::Playing)
                    && matches!(
                        self.answer_phase,
                        AnswerPhase::Generating | AnswerPhase::Done
                    )))
            || !level_db.is_finite()
        {
            return;
        }
        self.voice_expression = expression;
        self.reply_timing = if self.voice_phase == VoicePhase::Playing {
            reply_timing
        } else {
            None
        };
        self.voice_level_db = level_db.clamp(-90.0, 0.0);
        self.last_voice_level = Some(now);
        if self.voice_level_history.len() == AUDIO_HISTORY_SIZE {
            self.voice_level_history.pop_front();
        }
        self.voice_level_history.push_back(self.voice_level_db);
    }

    /// Present the worker's local error announcement for the matching request.
    pub(super) fn on_error_notice(&mut self, id: u64, playing: bool) {
        if id != self.detections || !self.voice_enabled || self.stopped {
            return;
        }
        if playing {
            if self.error_notice_started
                || self.microphone_recovering
                || !(self.answer_phase == AnswerPhase::Error
                    || self.speech_phase == TranscriptionPhase::Error
                    || self.voice_phase == VoicePhase::Error)
            {
                return;
            }
            self.error_notice_started = true;
            self.error_notice_previous_phase = self.voice_phase;
            self.voice_phase = VoicePhase::Waiting;
        } else if self.error_notice_started && self.voice_phase == VoicePhase::Waiting {
            self.voice_phase = self.error_notice_previous_phase;
            self.reset_voice_meter();
        }
    }

    /// Update capture progress and visible text for the active utterance.
    pub(super) fn on_transcription(
        &mut self,
        update: crate::worker::TranscriptionUpdate,
        now: Instant,
    ) {
        let crate::worker::TranscriptionUpdate {
            id,
            phase,
            text,
            message,
            elapsed_ms,
            silence_ms,
        } = update;
        if id != self.detections || !self.speech_busy() {
            return;
        }
        self.speech_phase = phase;
        if phase == TranscriptionPhase::Error {
            self.show_error(&message);
        }
        self.speech_message = message;
        self.speech_elapsed_ms = elapsed_ms;
        self.speech_silence_ms = silence_ms;
        self.transcript = text;
        if phase == TranscriptionPhase::Done {
            self.answer_scroll_pending = true;
            if self.answer_enabled && !self.transcript.trim().is_empty() {
                self.answer_phase = AnswerPhase::Generating;
                self.answer_started = Some(now);
            }
        }
        if !self.speech_busy() {
            self.confirmation_progress = 0;
        }
    }

    /// Update the shown reply while ignoring stale or private turn output.
    pub(super) fn on_answer(&mut self, id: u64, phase: AnswerPhase, text: String, message: String) {
        if id != self.detections
            || !self.answer_enabled
            || self.speech_phase != TranscriptionPhase::Done
            || self.answer_phase != AnswerPhase::Generating
        {
            return;
        }
        self.answer_phase = phase;
        if self.streaming && self.answer_text.is_empty() && !text.is_empty() {
            self.answer_scroll_pending = true;
        }
        self.answer_text = text;
        if phase == AnswerPhase::Error {
            self.show_error(&message);
            self.interrupt_research();
            self.reset_voice_meter();
        }
        self.answer_message = message;
        if phase == AnswerPhase::Error
            && matches!(
                self.voice_phase,
                VoicePhase::Generating | VoicePhase::Waiting | VoicePhase::Playing
            )
        {
            self.voice_phase = VoicePhase::Cancelled;
        }
        if phase != AnswerPhase::Generating {
            self.answer_started = None;
            self.answer_scroll_pending = true;
        }
    }

    /// Apply tool progress and sources to the appropriate research entry.
    pub(super) fn on_research(&mut self, update: crate::worker::ResearchUpdate, now: Instant) {
        let crate::worker::ResearchUpdate {
            id,
            phase,
            query,
            message,
            sources,
        } = update;
        if id != self.detections
            || !self.answer_enabled
            || self.speech_phase != TranscriptionPhase::Done
            || !matches!(
                self.answer_phase,
                AnswerPhase::Generating | AnswerPhase::Done
            )
            || (phase == ResearchPhase::Searching && self.answer_phase != AnswerPhase::Generating)
        {
            return;
        }
        if phase == ResearchPhase::Searching && self.research_started.is_none() {
            self.research_started = Some(now);
        }
        self.research_phase = Some(phase);
        self.research_query = query;
        if phase == ResearchPhase::Error {
            self.show_error(&message);
        }
        self.research_message = message;
        self.research_sources = sources;
    }
}
