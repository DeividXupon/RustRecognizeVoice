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
                if self.collection.is_some() || id <= self.detections {
                    return;
                }
                self.begin_turn(id, now);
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
                    && self.collection.is_none()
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
            WorkerEvent::CollectionState {
                samples,
                undo,
                directory,
            } => {
                self.on_collection_state(samples, undo, directory);
            }
            WorkerEvent::CaptureState { recording, device } => {
                self.device = device;
                self.listening = false;
                self.last_frame = None;
                self.level_db = -90.0;
                if recording {
                    self.level_history.clear();
                }
                if let Some(c) = &mut self.collection {
                    c.recording_since = recording.then_some(now);
                    c.pending = c.saving;
                }
            }
            WorkerEvent::PlaybackState { playing } => {
                if let Some(c) = &mut self.collection {
                    c.playing = playing;
                    c.pending = false;
                }
            }
            WorkerEvent::Notice { message, error } => {
                self.detail = message;
                if error {
                    self.last_chime_reason = None;
                }
                if let Some(c) = &mut self.collection {
                    c.notice_error = error;
                    c.pending = c.saving;
                    if error {
                        c.play_after_save = None;
                    }
                }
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
                self.detail = model_issue.unwrap_or_default();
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
                self.speech_message = issue.unwrap_or_default();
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
                id,
                level_db,
                playing,
            } => {
                self.on_voice_level(expression, id, level_db, playing, now);
            }
            WorkerEvent::Speaker {
                id,
                phase,
                speaker_id,
                message,
            } => {
                if id != self.detections
                    || !self.transcription_enabled
                    || self.demo
                    || self.collection.is_some()
                {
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
                if self.microphone_recovering
                    || self.collection.as_ref().is_some_and(|c| !c.recording())
                {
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
            }
            WorkerEvent::Error { message } => self.fail(message),
        }
    }
}
