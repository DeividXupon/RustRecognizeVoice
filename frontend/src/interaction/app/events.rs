//! Dispatch worker protocol events into the owning terminal state transition.

use super::*;

impl App {
    /// Apply one decoded worker event, preserving turn and panel request ownership.
    pub fn handle(&mut self, event: WorkerEvent, now: Instant) {
        // Failure is terminal for this session. Ignore late messages that could restart actions.
        if self.error {
            return;
        }
        match event {
            WorkerEvent::Registration {
                id,
                prompt,
                verifying,
            } => {
                if id == self.detections {
                    self.registration = prompt;
                    self.verifying_secret = verifying;
                }
            }
            WorkerEvent::Ntfy {
                id,
                phase,
                message,
                data,
            } => {
                self.on_ntfy(id, phase, message, data);
            }
            WorkerEvent::NtfyView {
                request,
                phase,
                message,
                data,
            } => {
                self.on_ntfy_view(request, phase, message, data);
            }
            WorkerEvent::Calendar {
                id,
                phase,
                message,
                data,
            } => {
                self.on_calendar(id, phase, message, data, now);
            }
            WorkerEvent::CalendarView {
                request,
                phase,
                message,
                data,
            } => {
                self.on_calendar_view(request, phase, message, data, now);
            }
            WorkerEvent::Weather {
                id,
                phase,
                message,
                data,
            } => {
                self.on_weather(id, phase, message, data);
            }
            WorkerEvent::PipelineReady {
                streaming,
                barge_in,
                output_device,
            } => {
                self.streaming = streaming;
                self.barge_in = barge_in;
                self.output_device = output_device;
            }
            WorkerEvent::WakeModel { word } => self.word = word,
            WorkerEvent::WakeSettings {
                threshold,
                confirm_frames,
                progress,
            } => {
                if threshold.is_finite()
                    && (0.0 < threshold && threshold <= 1.0)
                    && confirm_frames > 0
                {
                    self.threshold = threshold;
                    self.confirm_frames = confirm_frames;
                    self.confirmation_progress = progress.min(confirm_frames);
                }
            }
            WorkerEvent::TurnStarted { id, trigger } => {
                if id <= self.detections {
                    return;
                }
                self.begin_turn(id, now);
                self.typed_turn = trigger == "text";
                if self.typed_turn {
                    self.last_detection = None;
                    self.transcript.clear();
                    self.speech_phase = TranscriptionPhase::Transcribing;
                }
                if trigger == "followup" {
                    self.detail =
                        crate::tr!("Conversation follow-up", "Continuação da conversa").into();
                }
            }
            WorkerEvent::Conversation {
                id,
                remaining_seconds,
            } => {
                if id == self.detections {
                    self.conversation_remaining = remaining_seconds;
                }
            }
            WorkerEvent::Context {
                session_id,
                remaining_seconds,
                turns,
                active,
                message,
            } => {
                self.on_context(session_id, remaining_seconds, turns, active, message);
            }
            WorkerEvent::ContextReset { session_id } => {
                if self.transcription_enabled
                    && !self.demo
                    && self.context_active
                    && !session_id.is_empty()
                    && session_id == self.context_session_id
                    && session_id != self.last_reset_session_id
                {
                    self.last_reset_session_id = session_id;
                    self.context_reset_at = Some(now);
                    self.weather = None;
                    self.calendar = None;
                    self.ntfy = None;
                }
            }
            WorkerEvent::SessionReset { id } => {
                if id == self.detections && !self.demo {
                    self.clear_session(now);
                }
            }
            WorkerEvent::Notice { id, message, error } => {
                if id.is_some_and(|turn| turn != self.detections) {
                    return;
                }
                if error {
                    self.show_error(&message);
                    self.last_chime_reason = None;
                }
                self.detail = message;
            }
            WorkerEvent::Stopped => {
                self.stopped = true;
                self.reset_voice_meter();
            }
            WorkerEvent::Ready {
                device,
                model_loaded,
                model_issue,
            } => {
                self.device = device;
                self.model_loaded = model_loaded;
                if let Some(issue) = model_issue.as_deref() {
                    self.show_error(issue);
                }
                self.detail = model_issue.unwrap_or_default();
            }
            WorkerEvent::VoicePreparing { message } => {
                if self.last_frame.is_none() {
                    if let Some(message) = message {
                        self.voice_preparation_started.get_or_insert(now);
                        self.detail = message;
                    } else if self.voice_preparation_started.take().is_some() {
                        self.started = now;
                        self.detail.clear();
                    }
                }
            }
            WorkerEvent::SpeechReady {
                project,
                provider,
                model,
                issue,
            } => {
                self.speech_ready = issue.is_none();
                self.speech_project = project;
                self.speech_provider = provider.unwrap_or_else(|| "STT".into());
                self.speech_model = model;
                self.speech_phase = if self.speech_ready {
                    TranscriptionPhase::Idle
                } else {
                    TranscriptionPhase::Error
                };
                if let Some(issue) = issue.as_deref() {
                    self.show_error(issue);
                }
                self.speech_message = issue.unwrap_or_default();
            }
            WorkerEvent::TextReady { issue } => {
                self.text_ready = issue.is_none();
                if let Some(issue) = issue.as_deref() {
                    self.show_error(issue);
                }
                if self.text_only {
                    self.detail = issue.unwrap_or_default();
                    if !self.text_ready {
                        self.speech_phase = TranscriptionPhase::Error;
                    }
                }
            }
            WorkerEvent::MicrophoneState {
                recovering,
                message,
                device,
            } => {
                self.microphone_recovering = recovering;
                self.microphone_message = message;
                self.device = device;
                self.listening = false;
                self.score = None;
                self.recent_wake_scores.clear();
                self.level_db = -90.0;
                self.level_history.clear();
                self.confirmation_progress = 0;
                if recovering {
                    self.reset_voice_meter();
                    self.speaker_phase = SpeakerPhase::Idle;
                    self.speaker_id.clear();
                    self.speaker_message.clear();
                    self.microphone_recovery_started.get_or_insert(now);
                    self.pending_waiting_beep = None;
                } else {
                    self.microphone_recovery_started = None;
                    // A primeira amostra chegou; aguarda formar o bloco de 80 ms.
                    self.last_frame = Some(now);
                }
            }
            WorkerEvent::WaitingBeep { id, reason } => {
                if id == self.detections && self.speech_phase == TranscriptionPhase::Capturing {
                    self.pending_waiting_beep = Some(reason);
                }
            }
            WorkerEvent::ChimePlayed { id, reason } => {
                if id == self.detections && self.transcription_enabled && !self.demo {
                    self.last_chime_reason = Some(reason);
                }
            }
            WorkerEvent::FarewellStarted { id, message } => {
                self.on_farewell_started(id, message);
            }
            WorkerEvent::Answer {
                id,
                phase,
                text,
                message,
            } => {
                self.on_answer(id, phase, text, message);
            }
            WorkerEvent::Research(update) => self.on_research(update, now),
            WorkerEvent::ErrorNotice { id, playing } => {
                self.on_error_notice(id, playing);
            }
            WorkerEvent::Voice { id, phase, message } => {
                self.on_voice(id, phase, message);
            }
            WorkerEvent::VoiceLevel {
                expression,
                reply_timing,
                id,
                level_db,
                playing,
            } => {
                self.on_voice_level(expression, reply_timing, id, level_db, playing, now);
            }
            WorkerEvent::Speaker {
                id,
                phase,
                speaker_id,
                message,
            } => {
                if id != self.detections || !self.transcription_enabled || self.demo {
                    return;
                }
                // An identity applies only to this turn's utterance. Identification failures leave
                // capture, STT and the response running.
                self.speaker_phase = phase;
                self.speaker_id = speaker_id;
                self.speaker_message = message;
            }
            WorkerEvent::Transcription(update) => self.on_transcription(update, now),
            WorkerEvent::Frame {
                level_db,
                score,
                sequence: _,
            } => {
                if self.microphone_recovering {
                    return;
                }
                self.listening = true;
                self.last_frame = Some(now);
                self.level_db = level_db.clamp(-90.0, 0.0);
                if self.level_history.len() == AUDIO_HISTORY_SIZE {
                    self.level_history.pop_front();
                }
                self.level_history.push_back(self.level_db);
                self.score = score;
                if let Some(score) = score.filter(|score| (0.0..=1.0).contains(score)) {
                    self.recent_wake_scores
                        .retain(|(at, _)| now.saturating_duration_since(*at) < WAKE_SCORE_WINDOW);
                    self.recent_wake_scores.push_back((now, score));
                }
            }
            WorkerEvent::Error { message } => self.fail(message),
        }
    }
}
