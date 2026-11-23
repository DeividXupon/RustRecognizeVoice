use crate::collection::{Action, Collection};
use crate::{
    cli::Args,
    detection::Detector,
    worker::{
        AnswerPhase, ResearchPhase, ResearchSource, SpeakerPhase, TranscriptionPhase, VoicePhase,
        WorkerCommand, WorkerEvent,
    },
};
use std::collections::VecDeque;
use std::time::{Duration, Instant};

const AUDIO_HISTORY_SIZE: usize = 100;

pub struct App {
    pub ntfy: Option<crate::ntfy::Panel>,
    ntfy_sequence: u64,
    pub calendar: Option<crate::calendar::CalendarPanel>,
    calendar_view_sequence: u64,
    pub weather: Option<crate::weather::WeatherPanel>,
    pub collection: Option<Collection>,
    pub stopped: bool,
    pub word: String,
    pub demo: bool,
    pub device: String,
    pub listening: bool,
    pub microphone_recovering: bool,
    pub microphone_message: String,
    microphone_recovery_started: Option<Instant>,
    pub model_loaded: bool,
    pub detail: String,
    pub error: bool,
    pub level_db: f32,
    pub level_history: VecDeque<f32>,
    pub score: Option<f32>,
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
    pub transcript_scroll: u16,
    pub speech_elapsed_ms: u64,
    pub speech_silence_ms: u64,
    pub answer_enabled: bool,
    pub answer_phase: AnswerPhase,
    pub answer_text: String,
    pub answer_message: String,
    pub answer_scroll_pending: bool,
    pub research_phase: Option<ResearchPhase>,
    pub research_tool: String,
    pub research_query: String,
    pub research_message: String,
    pub research_sources: Vec<ResearchSource>,
    pub voice_enabled: bool,
    pub voice_phase: VoicePhase,
    pub voice_message: String,
    pub voice_level_db: f32,
    pub voice_level_history: VecDeque<f32>,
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
    wake_pending: bool,
    answer_started: Option<Instant>,
    research_started: Option<Instant>,
    last_sequence: u64,
    pending_speech: Option<WorkerCommand>,
    pending_waiting_beep: Option<String>,
    pub last_chime_reason: Option<String>,
    last_waiting_beep: Option<Instant>,
    farewell_started: bool,
    pub error_notice_started: bool,
    error_notice_previous_phase: VoicePhase,
    started: Instant,
    last_frame: Option<Instant>,
    detector: Detector,
}

impl App {
    pub fn new(args: &Args) -> Self {
        Self {
            ntfy: None,
            ntfy_sequence: 0,
            calendar: None,
            calendar_view_sequence: 0,
            weather: None,
            collection: args
                .collect
                .then(|| Collection::new(args.samples_dir.display().to_string())),
            stopped: false,
            word: args.word.clone(),
            demo: args.demo,
            device: "—".into(),
            listening: false,
            microphone_recovering: false,
            microphone_message: String::new(),
            microphone_recovery_started: None,
            model_loaded: false,
            error: false,
            detail: if args.collect {
                "Abrindo a coleção de amostras…"
            } else if args.demo {
                "O app não abre o microfone neste modo. Reinicie sem --demo para ouvir."
            } else {
                "Iniciando áudio e detector…"
            }
            .into(),
            level_db: -90.0,
            level_history: VecDeque::with_capacity(AUDIO_HISTORY_SIZE),
            score: None,
            detections: 0,
            last_detection: None,
            transcription_enabled: !args.no_transcription && !args.collect,
            speech_ready: false,
            speech_project: None,
            speech_provider: "ElevenLabs".into(),
            speech_model: None,
            speech_phase: TranscriptionPhase::Idle,
            speech_message: "Preparando transcrição ElevenLabs…".into(),
            transcript: String::new(),
            transcript_scroll: 0,
            speech_elapsed_ms: 0,
            speech_silence_ms: 0,
            answer_enabled: !args.no_answer
                && !args.no_transcription
                && !args.collect
                && !args.demo,
            answer_phase: AnswerPhase::Idle,
            answer_text: String::new(),
            answer_message: String::new(),
            answer_scroll_pending: false,
            research_phase: None,
            research_tool: String::new(),
            research_query: String::new(),
            research_message: String::new(),
            research_sources: Vec::new(),
            answer_started: None,
            research_started: None,
            voice_enabled: !args.no_voice
                && !args.no_answer
                && !args.no_transcription
                && !args.collect
                && !args.demo,
            voice_phase: VoicePhase::Idle,
            voice_message: String::new(),
            voice_level_db: -90.0,
            voice_level_history: VecDeque::with_capacity(AUDIO_HISTORY_SIZE),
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
            wake_pending: false,
            last_sequence: 0,
            pending_speech: None,
            pending_waiting_beep: None,
            last_chime_reason: None,
            last_waiting_beep: None,
            farewell_started: false,
            error_notice_started: false,
            error_notice_previous_phase: VoicePhase::Idle,
            last_frame: None,
            started: Instant::now(),
            detector: Detector::new(
                args.threshold,
                args.confirm_frames,
                Duration::from_millis(args.cooldown_ms),
            ),
        }
    }

    pub fn handle(&mut self, event: WorkerEvent, now: Instant) {
        // Uma falha é terminal nesta sessão; mensagens atrasadas não reativam ações.
        if self.error {
            return;
        }
        match event {
            WorkerEvent::Ntfy {
                id,
                phase,
                message,
                data,
            } => {
                if id != self.detections || !self.answer_enabled || self.collection.is_some() {
                    return;
                }
                let origin = crate::ntfy::Origin::Voice(id);
                if phase == ResearchPhase::Searching {
                    self.close_calendar();
                    self.close_weather();
                    self.ntfy = Some(crate::ntfy::Panel::new(origin));
                }
                if let Some(panel) = &mut self.ntfy
                    && panel.origin == crate::ntfy::Origin::Voice(id)
                {
                    panel.update(phase, message, data);
                }
            }
            WorkerEvent::NtfyView {
                request,
                phase,
                message,
                data,
            } => {
                if let Some(panel) = &mut self.ntfy
                    && panel.origin == crate::ntfy::Origin::View(request)
                {
                    panel.update(phase, message, data);
                }
            }
            WorkerEvent::Calendar {
                id,
                phase,
                message,
                data,
            } => {
                if id != self.detections || !self.answer_enabled || self.collection.is_some() {
                    return;
                }
                let origin = crate::calendar::Origin::Voice(id);
                if phase == ResearchPhase::Searching {
                    self.close_ntfy();
                    self.close_weather();
                    self.calendar = Some(crate::calendar::CalendarPanel::loading(origin, now));
                }
                if let Some(panel) = &mut self.calendar
                    && panel.origin == origin
                {
                    panel.phase = phase;
                    panel.message = message;
                    panel.data = data;
                    panel.focused_at = now;
                    panel.scroll = 0;
                }
            }
            WorkerEvent::CalendarView {
                request,
                phase,
                message,
                data,
            } => {
                if let Some(panel) = &mut self.calendar
                    && panel.origin == crate::calendar::Origin::View(request)
                {
                    panel.phase = phase;
                    panel.message = message;
                    panel.data = data;
                    panel.focused_at = now;
                    panel.scroll = 0;
                }
            }
            WorkerEvent::Weather {
                id,
                phase,
                message,
                data,
            } => {
                if id != self.detections || !self.answer_enabled || self.collection.is_some() {
                    return;
                }
                if phase == ResearchPhase::Searching {
                    self.close_ntfy();
                    self.close_calendar();
                }
                let visible = self
                    .weather
                    .as_ref()
                    .filter(|panel| panel.request_id == id)
                    .is_none_or(|panel| panel.visible);
                self.weather = Some(crate::weather::WeatherPanel {
                    request_id: id,
                    visible,
                    phase,
                    message,
                    data,
                });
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
            WorkerEvent::TurnStarted { id, trigger } => {
                if !self.streaming || id <= self.detections {
                    return;
                }
                self.begin_turn(id, now);
                self.pending_speech = None;
                self.wake_pending = false;
                if trigger == "followup" {
                    self.detail = "Continuação da conversa".into();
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
                if self.transcription_enabled && !self.demo && self.collection.is_none() {
                    // O contexto pertence à conversa persistida, não ao ID da
                    // captura atual. Reiniciar a escuta não reinicia sua duração.
                    if session_id != self.context_session_id || !active {
                        self.context_reset_at = None;
                    }
                    self.context_session_id = session_id;
                    self.context_remaining_seconds = remaining_seconds;
                    self.context_turns = turns;
                    self.context_active = active;
                    self.context_was_active |= active;
                    self.context_message = message;
                }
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
                if let Some(c) = &mut self.collection {
                    let previous = c.samples.get(c.selected).map(|sample| sample.name.clone());
                    c.selected = previous
                        .and_then(|name| samples.iter().position(|sample| sample.name == name))
                        .unwrap_or_else(|| samples.len().saturating_sub(1));
                    c.samples = samples;
                    c.undo = undo;
                    c.directory = directory;
                    c.ready = true;
                    c.pending = false;
                    c.saving = false;
                }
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
                self.speech_provider = provider.unwrap_or_else(|| "ElevenLabs".into());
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
                self.detector.reset_confirmation();
                if recovering {
                    self.reset_voice_meter();
                    self.speaker_phase = SpeakerPhase::Idle;
                    self.speaker_id.clear();
                    self.speaker_message.clear();
                    self.microphone_recovery_started.get_or_insert(now);
                    self.pending_speech = None;
                    self.wake_pending = false;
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
            WorkerEvent::Answer {
                id,
                phase,
                text,
                message,
            } => {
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
                self.answer_message = message;
                if phase == AnswerPhase::Error {
                    self.interrupt_research();
                    self.reset_voice_meter();
                }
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
                    self.transcript_scroll = 0;
                    self.answer_scroll_pending = true;
                }
            }
            WorkerEvent::Research {
                id,
                phase,
                tool,
                query,
                message,
                sources,
            } => {
                if id != self.detections
                    || !self.answer_enabled
                    || self.speech_phase != TranscriptionPhase::Done
                    || !matches!(
                        self.answer_phase,
                        AnswerPhase::Generating | AnswerPhase::Done
                    )
                    || (phase == ResearchPhase::Searching
                        && self.answer_phase != AnswerPhase::Generating)
                {
                    return;
                }
                if phase == ResearchPhase::Searching && self.research_started.is_none() {
                    self.research_started = Some(now);
                }
                self.research_phase = Some(phase);
                self.research_tool = tool;
                self.research_query = query;
                self.research_message = message;
                self.research_sources = sources;
            }
            WorkerEvent::ErrorNotice { id, playing } => {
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
            WorkerEvent::Voice { id, phase, message } => {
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
                // Eventos terminais e cancelados não podem voltar a "falando".
                if matches!(
                    self.voice_phase,
                    VoicePhase::Done | VoicePhase::Cancelled | VoicePhase::Error
                ) {
                    return;
                }
                self.voice_phase = phase;
                self.voice_message = message;
                if !matches!(phase, VoicePhase::Waiting | VoicePhase::Playing) {
                    self.reset_voice_meter();
                }
                if phase == VoicePhase::Error {
                    self.answer_scroll_pending = true;
                }
            }
            WorkerEvent::VoiceLevel {
                id,
                level_db,
                playing,
            } => {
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
                self.voice_level_db = level_db.clamp(-90.0, 0.0);
                self.last_voice_level = Some(now);
                if self.voice_level_history.len() == AUDIO_HISTORY_SIZE {
                    self.voice_level_history.pop_front();
                }
                self.voice_level_history.push_back(self.voice_level_db);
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
                // Uma identidade só vale para a fala deste turno. Falhas deste
                // serviço não mudam o estado do microfone, STT ou resposta.
                self.speaker_phase = phase;
                self.speaker_id = speaker_id;
                self.speaker_message = message;
            }
            WorkerEvent::Transcription {
                id,
                phase,
                text,
                message,
                elapsed_ms,
                silence_ms,
            } => {
                if id != self.detections || !self.speech_busy() {
                    return;
                }
                self.speech_phase = phase;
                self.speech_message = message;
                self.speech_elapsed_ms = elapsed_ms;
                self.speech_silence_ms = silence_ms;
                self.transcript = text;
                if phase == TranscriptionPhase::Done {
                    self.transcript_scroll = 0;
                    if self.answer_enabled && !self.transcript.trim().is_empty() {
                        self.answer_phase = AnswerPhase::Generating;
                        self.answer_started = Some(now);
                        self.answer_scroll_pending = true;
                    }
                }
                if !self.speech_busy() {
                    self.detector.reset_confirmation();
                }
            }
            WorkerEvent::Frame {
                level_db,
                score,
                sequence,
            } => {
                if self.microphone_recovering
                    || self.collection.as_ref().is_some_and(|c| !c.recording())
                {
                    return;
                }
                self.listening = true;
                self.last_frame = Some(now);
                self.last_sequence = sequence;
                self.level_db = level_db.clamp(-90.0, 0.0);
                if self.level_history.len() == AUDIO_HISTORY_SIZE {
                    self.level_history.pop_front();
                }
                self.level_history.push_back(self.level_db);
                self.score = score;
                if score.is_none() {
                    self.detector.reset_confirmation();
                }
                if self.model_loaded
                    && !self.speech_busy()
                    && !self.wake_pending
                    && (!matches!(self.voice_phase, VoicePhase::Playing | VoicePhase::Waiting)
                        || (self.streaming && self.barge_in))
                    && let Some(score) = score
                    && self.detector.update(score, now)
                {
                    self.on_wake(now);
                }
            }
            WorkerEvent::Error { message } => self.fail(message),
        }
    }

    pub fn close_ntfy(&mut self) -> bool {
        if let Some(panel) = &mut self.ntfy
            && panel.visible
        {
            panel.visible = false;
            return true;
        }
        false
    }

    pub fn ntfy_action(&mut self, action: &str) -> Option<WorkerCommand> {
        let person_id = self
            .ntfy
            .as_ref()
            .and_then(|p| p.person())
            .map(|p| p.id.clone())
            .unwrap_or_default();
        if action != "view" {
            let panel = self.ntfy.as_ref()?;
            if panel.phase == ResearchPhase::Searching || person_id.is_empty() {
                return None;
            }
            if action == "confirm"
                && (panel.person()?.status == "confirmed"
                    || panel.person()?.test_status != "scheduled")
            {
                return None;
            }
        }
        self.close_calendar();
        self.close_weather();
        self.ntfy_sequence += 1;
        let request = self.ntfy_sequence;
        let panel = self
            .ntfy
            .get_or_insert_with(|| crate::ntfy::Panel::new(crate::ntfy::Origin::View(request)));
        panel.origin = crate::ntfy::Origin::View(request);
        panel.visible = true;
        panel.phase = ResearchPhase::Searching;
        panel.message = match action {
            "test" => "Agendando teste para daqui a dez minutos…",
            "confirm" => "Salvando sua confirmação…",
            _ => "Atualizando configurações…",
        }
        .into();
        Some(WorkerCommand::NtfySettings {
            request,
            action: action.into(),
            person_id,
        })
    }

    pub fn close_calendar(&mut self) -> bool {
        if let Some(panel) = &mut self.calendar
            && panel.visible
        {
            panel.visible = false;
            return true;
        }
        false
    }

    pub fn open_calendar(&mut self, date: String, now: Instant) -> WorkerCommand {
        self.close_ntfy();
        self.close_weather();
        self.calendar_view_sequence += 1;
        let request = self.calendar_view_sequence;
        self.calendar = Some(crate::calendar::CalendarPanel::loading(
            crate::calendar::Origin::View(request),
            now,
        ));
        WorkerCommand::CalendarView { request, date }
    }

    pub fn calendar_key(
        &mut self,
        key: ratatui::crossterm::event::KeyCode,
        now: Instant,
    ) -> Option<WorkerCommand> {
        use crate::calendar::Date;
        use ratatui::crossterm::event::KeyCode;
        if key == KeyCode::Char('t') || key == KeyCode::Char('T') {
            return Some(self.open_calendar(String::new(), now));
        }
        let panel = self.calendar.as_mut()?;
        if key == KeyCode::PageDown {
            panel.scroll = panel.scroll.saturating_add(3);
            return None;
        }
        if key == KeyCode::PageUp {
            panel.scroll = panel.scroll.saturating_sub(3);
            return None;
        }
        let data = panel.data.as_mut()?;
        let current = Date::parse(&data.selected_date)?;
        let target = match key {
            KeyCode::Left => current.shift_day(-1),
            KeyCode::Right => current.shift_day(1),
            KeyCode::Up => current.shift_day(-7),
            KeyCode::Down => current.shift_day(7),
            KeyCode::Char('[') => current.shift_month(-1),
            KeyCode::Char(']') => current.shift_month(1),
            _ => None,
        }?;
        if target.month == current.month && target.year == current.year {
            data.selected_date = target.iso();
            panel.focused_at = now;
            panel.scroll = 0;
            None
        } else {
            Some(self.open_calendar(target.iso(), now))
        }
    }

    pub fn close_weather(&mut self) -> bool {
        if let Some(panel) = self.weather.as_mut()
            && panel.visible
        {
            panel.visible = false;
            return true;
        }
        false
    }

    pub fn speech_busy(&self) -> bool {
        matches!(
            self.speech_phase,
            TranscriptionPhase::Capturing | TranscriptionPhase::Transcribing
        )
    }

    pub fn voice_audio_active(&self) -> bool {
        self.last_voice_level.is_some()
    }

    fn reset_voice_meter(&mut self) {
        self.last_voice_level = None;
        self.voice_level_db = -90.0;
        self.voice_level_history.clear();
    }

    pub fn take_speech_command(&mut self) -> Option<WorkerCommand> {
        self.pending_speech.take()
    }

    pub fn take_waiting_beep(&mut self, now: Instant) -> Option<String> {
        let reason = self.pending_waiting_beep.take()?;
        if self.error
            || self.stopped
            || self.demo
            || self.collection.is_some()
            || self.speech_phase != TranscriptionPhase::Capturing
            || self
                .last_waiting_beep
                .is_some_and(|last| now.duration_since(last) < Duration::from_millis(3500))
        {
            return None;
        }
        // Protege também contra eventos acumulados no pipe chegando juntos à TUI.
        self.last_waiting_beep = Some(now);
        Some(reason)
    }

    pub fn threshold(&self) -> f32 {
        self.detector.threshold()
    }

    pub fn confirm_frames(&self) -> u8 {
        self.detector.confirm_frames()
    }

    pub fn confirmation_progress(&self) -> u8 {
        self.detector.progress()
    }

    pub fn adjust_threshold(&mut self, increase: bool) {
        if self.error || self.collection.is_some() {
            return;
        }
        self.detector.adjust_threshold(increase);
        if self.model_loaded || self.demo {
            self.detail = format!(
                "Mínimo {:.2} · {} blocos para confirmar. + exige mais; - aceita mais.",
                self.threshold(),
                self.confirm_frames(),
            );
        }
    }

    pub fn collection_command(&mut self, action: Action) -> Option<WorkerCommand> {
        let c = self.collection.as_mut()?;
        let command = c.command(action);
        if matches!(action, Action::PlayLast | Action::PlaySelected) {
            if command.is_some() {
                self.detail = "Preparando reprodução…".into();
            } else {
                self.detail = if c.play_after_save.is_some() {
                    "Salvando… a última gravação será reproduzida em seguida."
                } else if !c.ready {
                    "A coleção ainda não está disponível para reproduzir."
                } else if c.recording() {
                    "Clique esquerdo para parar e salvar antes de ouvir."
                } else if c.pending {
                    "Aguarde a operação atual terminar para ouvir."
                } else {
                    "Nenhuma gravação salva para reproduzir."
                }
                .into();
                c.notice_error = c.play_after_save.is_none();
            }
        }
        command
    }

    pub fn fail(&mut self, message: String) {
        self.error = true;
        self.listening = false;
        self.score = None;
        self.level_db = -90.0;
        self.level_history.clear();
        self.reset_voice_meter();
        self.detail = message;
        self.pending_speech = None;
        self.interrupt_research();
        if self.speaker_phase == SpeakerPhase::Identifying {
            self.speaker_phase = SpeakerPhase::Error;
            self.speaker_id.clear();
            self.speaker_message =
                "Identificação interrompida pelo encerramento do detector.".into();
        }
        if matches!(
            self.voice_phase,
            VoicePhase::Generating | VoicePhase::Waiting | VoicePhase::Playing
        ) {
            self.voice_phase = VoicePhase::Error;
            self.voice_message = "Voz interrompida pelo encerramento do detector.".into();
        }
        if self.answer_phase == AnswerPhase::Generating {
            self.answer_phase = AnswerPhase::Error;
            self.answer_message = "Resposta interrompida pelo encerramento do detector.".into();
            self.answer_started = None;
            self.answer_scroll_pending = true;
        }
        if self.speech_busy() {
            self.speech_phase = TranscriptionPhase::Error;
            self.speech_message = "Captura interrompida; o comando não foi concluído.".into();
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
                    "Play TV demorou para concluir. Confira o estado do jogo no PC."
                } else if self.research_started.is_some() {
                    "A resposta com pesquisa demorou para concluir. Tente outra ativação."
                } else {
                    "O Gemini demorou para responder. Tente outra ativação."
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
            // No modo de coleta, ficar parado é esperado. O backend monitora a captura.
            if !c.ready && now.duration_since(self.started) > Duration::from_secs(30) {
                self.fail("O coletor não iniciou. Consulte logs/worker.log.".into());
            }
            return;
        }
        if let Some(started) = self.microphone_recovery_started {
            if now.duration_since(started) > Duration::from_secs(15) {
                self.fail("A reconexão do microfone não respondeu em 15 s. Verifique a entrada e reinicie.".into());
            }
            return;
        }
        if let Some(last) = self.last_frame {
            if now.duration_since(last) > Duration::from_secs(5) {
                self.fail(
                    "O microfone parou de enviar áudio. Verifique a entrada e reinicie.".into(),
                );
            }
        } else if now.duration_since(self.started) > Duration::from_secs(60) {
            self.fail(
                "O detector não iniciou em 60 s. Consulte logs/worker.log e reinicie.".into(),
            );
        }
    }

    /// Confirma a palavra e solicita a captura do comando sem bloquear a interface.
    fn on_wake(&mut self, now: Instant) {
        if self.streaming && self.speech_ready {
            self.wake_pending = true;
            self.pending_speech = Some(WorkerCommand::Wake {
                after_frame: self.last_sequence,
            });
            return;
        }
        self.begin_turn(self.detections + 1, now);
        if self.transcription_enabled && self.speech_ready && !self.demo {
            self.pending_speech = Some(WorkerCommand::Transcribe {
                id: self.detections,
                after_frame: self.last_sequence,
            });
        }
    }

    fn begin_turn(&mut self, id: u64, now: Instant) {
        // Uma nova pessoa pode estar falando: não reutilize o cadastro exibido antes.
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
        self.detector.reset_confirmation();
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

    fn interrupt_research(&mut self) {
        if self.research_phase == Some(ResearchPhase::Searching) {
            self.research_phase = Some(ResearchPhase::Error);
            self.research_message = if self.research_tool == "play_tv" {
                "Play TV interrompido. Confira o estado do jogo no PC."
            } else {
                "Pesquisa interrompida."
            }
            .into();
        }
    }

    pub fn simulate(&mut self, now: Instant) {
        if self.demo {
            self.on_wake(now);
        }
    }

    pub fn confirming(&self, now: Instant) -> bool {
        !self.error
            && self
                .last_detection
                .is_some_and(|last| now.duration_since(last) < Duration::from_millis(1500))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use clap::Parser;

    fn voice_level_event(id: u64, level_db: f32, playing: bool) -> WorkerEvent {
        WorkerEvent::VoiceLevel {
            id,
            level_db,
            playing,
        }
    }

    #[test]
    fn error_notice_keeps_failure_and_accepts_only_current_notice_audio() {
        let now = Instant::now();
        let mut app = ready_speech_app();
        app.on_wake(now);
        app.handle(
            speech_event(1, TranscriptionPhase::Done, "Remova o evento"),
            now,
        );
        app.handle(answer_event(1, AnswerPhase::Error, ""), now);
        let notice = |id, playing| WorkerEvent::ErrorNotice { id, playing };
        app.handle(notice(0, true), now);
        assert!(!app.error_notice_started);
        app.handle(notice(1, true), now);
        assert_eq!(app.voice_phase, VoicePhase::Waiting);
        assert_eq!(app.answer_phase, AnswerPhase::Error);
        app.handle(voice_level_event(1, -20.0, true), now);
        assert!(app.voice_audio_active());
        app.handle(notice(1, false), now);
        assert!(!app.voice_audio_active());
        app.handle(notice(1, true), now);
        app.handle(voice_level_event(1, -20.0, true), now);
        assert!(!app.voice_audio_active());
        app.begin_turn(2, now);
        assert!(!app.error_notice_started);
        app.handle(notice(1, true), now);
        assert!(!app.error_notice_started);
    }

    #[test]
    fn output_levels_keep_microphone_history_separate_for_presets_and_answers() {
        let now = Instant::now();
        let mut app = ready_speech_app();
        app.on_wake(now);
        app.streaming = true;
        app.handle(speech_event(1, TranscriptionPhase::Done, "Olá"), now);
        for phase in [VoicePhase::Waiting, VoicePhase::Playing] {
            app.handle(
                WorkerEvent::Voice {
                    id: 1,
                    phase,
                    message: String::new(),
                },
                now,
            );
            for sequence in 0..120 {
                app.handle(voice_level_event(1, -12.0, true), now);
                app.handle(
                    WorkerEvent::Frame {
                        level_db: -38.0,
                        score: None,
                        sequence,
                    },
                    now,
                );
            }
            assert!(app.voice_audio_active());
            assert!(app.listening);
            assert_eq!(app.voice_level_db, -12.0);
            assert_eq!(app.level_db, -38.0);
            assert_eq!(app.voice_level_history.len(), AUDIO_HISTORY_SIZE);
            assert!(app.voice_level_history.iter().all(|level| *level == -12.0));
            assert!(app.level_history.iter().all(|level| *level == -38.0));
            app.handle(voice_level_event(1, f32::NAN, true), now);
            assert_eq!(app.voice_level_db, -12.0);
            app.handle(voice_level_event(1, -90.0, false), now);
            assert!(!app.voice_audio_active());
            assert!(app.voice_level_history.is_empty());
            assert_eq!(app.level_db, -38.0);
        }
    }

    #[test]
    fn farewell_plays_after_reply_without_reopening_followup_or_replacing_text() {
        let now = Instant::now();
        let mut app = ready_speech_app();
        app.on_wake(now);
        app.streaming = true;
        app.handle(speech_event(1, TranscriptionPhase::Done, "Pergunta"), now);
        app.handle(answer_event(1, AnswerPhase::Done, "Resposta"), now);
        app.handle(
            WorkerEvent::Voice {
                id: 1,
                phase: VoicePhase::Done,
                message: String::new(),
            },
            now,
        );
        let farewell = |id| WorkerEvent::FarewellStarted {
            id,
            message: "Por ora… é tudo.".into(),
        };
        app.conversation_remaining = 5;
        app.handle(farewell(1), now);
        assert_eq!(app.voice_phase, VoicePhase::Done);
        app.conversation_remaining = 0;
        app.handle(farewell(99), now);
        assert_eq!(app.voice_phase, VoicePhase::Done);
        app.handle(farewell(1), now);
        assert_eq!(app.voice_phase, VoicePhase::Playing);
        app.handle(voice_level_event(1, -12.0, true), now);
        assert!(app.voice_audio_active());
        assert_eq!(app.answer_text, "Resposta");
        assert_eq!(app.conversation_remaining, 0);
        app.handle(
            WorkerEvent::Voice {
                id: 1,
                phase: VoicePhase::Cancelled,
                message: String::new(),
            },
            now,
        );
        app.handle(farewell(1), now);
        assert_eq!(app.voice_phase, VoicePhase::Cancelled);
        assert!(!app.voice_audio_active());
    }

    #[test]
    fn attention_meter_does_not_finish_capture_or_require_an_answer() {
        let now = Instant::now();
        let mut app = ready_speech_app();
        app.on_wake(now);
        app.streaming = true;
        app.handle(voice_level_event(1, -15.0, true), now);
        assert!(app.voice_audio_active());
        assert_eq!(app.speech_phase, TranscriptionPhase::Capturing);
        app.handle(voice_level_event(1, -90.0, false), now);
        assert!(!app.voice_audio_active());
        assert_eq!(app.speech_phase, TranscriptionPhase::Capturing);
    }

    #[test]
    fn output_meter_ignores_old_turns_and_cannot_restart_after_cancellation() {
        let now = Instant::now();
        let mut app = ready_speech_app();
        app.on_wake(now);
        app.handle(speech_event(1, TranscriptionPhase::Done, "Olá"), now);
        let waiting = |id| WorkerEvent::Voice {
            id,
            phase: VoicePhase::Waiting,
            message: String::new(),
        };
        app.handle(waiting(1), now);
        app.handle(voice_level_event(1, -20.0, true), now);
        app.tick(now + Duration::from_millis(500));
        assert!(!app.voice_audio_active());
        app.handle(voice_level_event(1, -20.0, true), now);
        app.begin_turn(2, now);
        assert!(!app.voice_audio_active());
        app.handle(
            speech_event(2, TranscriptionPhase::Done, "Outra pergunta"),
            now,
        );
        app.handle(waiting(2), now);
        app.handle(voice_level_event(1, -5.0, true), now);
        assert!(!app.voice_audio_active());
        app.handle(voice_level_event(2, -20.0, true), now);
        app.handle(voice_level_event(1, -90.0, false), now);
        assert!(app.voice_audio_active());
        app.handle(
            WorkerEvent::Voice {
                id: 2,
                phase: VoicePhase::Cancelled,
                message: String::new(),
            },
            now,
        );
        assert!(!app.voice_audio_active());
        app.handle(voice_level_event(2, -5.0, true), now);
        assert!(!app.voice_audio_active());
    }

    #[test]
    fn interrupted_output_clears_meter_on_error_recovery_and_stop() {
        let now = Instant::now();
        for event in [
            WorkerEvent::Voice {
                id: 1,
                phase: VoicePhase::Error,
                message: "Saída indisponível".into(),
            },
            answer_event(1, AnswerPhase::Error, ""),
            WorkerEvent::MicrophoneState {
                recovering: true,
                message: "Reconectando".into(),
                device: "test".into(),
            },
            WorkerEvent::Stopped,
            WorkerEvent::Error {
                message: "Falha no áudio".into(),
            },
        ] {
            let mut app = ready_speech_app();
            app.on_wake(now);
            app.handle(speech_event(1, TranscriptionPhase::Done, "Olá"), now);
            app.handle(
                WorkerEvent::Voice {
                    id: 1,
                    phase: VoicePhase::Waiting,
                    message: String::new(),
                },
                now,
            );
            app.handle(voice_level_event(1, -20.0, true), now);
            assert!(app.voice_audio_active());
            app.handle(event, now);
            assert!(!app.voice_audio_active());
            app.handle(voice_level_event(1, -5.0, true), now);
            assert!(!app.voice_audio_active());
        }
    }

    fn waiting_beep_event(id: u64) -> WorkerEvent {
        WorkerEvent::WaitingBeep {
            id,
            reason: "Pausa sem fala · 512ms".into(),
        }
    }

    fn speech_event(id: u64, phase: TranscriptionPhase, text: &str) -> WorkerEvent {
        WorkerEvent::Transcription {
            id,
            phase,
            text: text.into(),
            message: String::new(),
            elapsed_ms: 2000,
            silence_ms: 1000,
        }
    }

    fn ready_speech_app() -> App {
        let mut app = App::new(&Args::parse_from(["xupon"]));
        let now = Instant::now();
        app.handle(
            WorkerEvent::Ready {
                device: "test".into(),
                model_loaded: true,
                model_issue: None,
            },
            now,
        );
        app.handle(
            WorkerEvent::SpeechReady {
                project: Some("test-project".into()),
                provider: Some("ElevenLabs".into()),
                model: Some("scribe_v3_live".into()),
                issue: None,
            },
            now,
        );
        app
    }

    fn answer_event(id: u64, phase: AnswerPhase, text: &str) -> WorkerEvent {
        WorkerEvent::Answer {
            id,
            phase,
            text: text.into(),
            message: String::new(),
        }
    }

    fn research_event(id: u64, phase: ResearchPhase) -> WorkerEvent {
        WorkerEvent::Research {
            id,
            phase,
            tool: String::new(),
            query: "previsão do tempo".into(),
            message: if phase == ResearchPhase::Error {
                "Sem conexão".into()
            } else {
                String::new()
            },
            sources: if phase == ResearchPhase::Done {
                vec![ResearchSource {
                    title: "Fonte".into(),
                    url: "https://example.org/".into(),
                }]
            } else {
                Vec::new()
            },
        }
    }

    #[test]
    fn research_belongs_to_current_turn_and_remains_visible_after_answer_and_voice() {
        for streaming in [false, true] {
            let mut app = ready_speech_app();
            let now = Instant::now();
            app.streaming = streaming;
            app.begin_turn(1, now);
            app.handle(research_event(1, ResearchPhase::Searching), now);
            assert_eq!(app.research_phase, None);
            app.handle(
                speech_event(1, TranscriptionPhase::Done, "Vai chover?"),
                now,
            );
            app.handle(research_event(0, ResearchPhase::Searching), now);
            assert_eq!(app.research_phase, None);
            app.handle(research_event(1, ResearchPhase::Searching), now);
            assert_eq!(app.research_phase, Some(ResearchPhase::Searching));
            app.handle(research_event(1, ResearchPhase::Done), now);
            app.handle(
                answer_event(1, AnswerPhase::Done, "Há previsão de chuva."),
                now,
            );
            app.handle(
                WorkerEvent::Voice {
                    id: 1,
                    phase: VoicePhase::Done,
                    message: String::new(),
                },
                now,
            );
            assert_eq!(app.research_phase, Some(ResearchPhase::Done));
            assert_eq!(app.research_sources[0].url, "https://example.org/");
            assert_eq!(app.transcript, "Vai chover?");
            assert_eq!(app.answer_text, "Há previsão de chuva.");
            app.handle(research_event(1, ResearchPhase::Searching), now);
            assert_eq!(app.research_phase, Some(ResearchPhase::Done));
            app.begin_turn(2, now);
            app.handle(research_event(1, ResearchPhase::Done), now);
            assert_eq!(app.research_phase, None);
            assert!(app.research_query.is_empty());
            assert!(app.research_sources.is_empty());
            app.handle(speech_event(2, TranscriptionPhase::Done, "E amanhã?"), now);
            app.handle(research_event(2, ResearchPhase::Error), now);
            assert_eq!(app.research_phase, Some(ResearchPhase::Error));
            assert_eq!(app.research_message, "Sem conexão");
            assert_eq!(app.answer_phase, AnswerPhase::Generating);
            assert!(!app.error);
        }
    }

    #[test]
    fn research_watchdog_allows_search_but_does_not_renew_for_repeated_events() {
        let mut app = ready_speech_app();
        let now = Instant::now();
        app.begin_turn(1, now);
        app.handle(
            speech_event(1, TranscriptionPhase::Done, "Pesquisa o clima"),
            now,
        );
        app.handle(
            research_event(1, ResearchPhase::Searching),
            now + Duration::from_secs(2),
        );
        for elapsed in [61, 130, 180] {
            let time = now + Duration::from_secs(elapsed);
            app.handle(
                WorkerEvent::Frame {
                    level_db: -30.0,
                    score: None,
                    sequence: elapsed,
                },
                time,
            );
            app.handle(research_event(1, ResearchPhase::Searching), time);
            app.tick(time);
            assert_eq!(app.answer_phase, AnswerPhase::Generating);
        }
        let timeout = now + Duration::from_secs(182);
        app.tick(timeout);
        assert_eq!(app.answer_phase, AnswerPhase::Error);
        assert_eq!(app.research_phase, Some(ResearchPhase::Error));
        assert_eq!(app.research_message, "Pesquisa interrompida.");
        assert!(!app.error);
    }

    #[test]
    fn explicit_context_reset_has_temporary_notice_and_rejects_old_or_duplicate_events() {
        let mut app = ready_speech_app();
        let now = Instant::now();
        let context = |id: &str| WorkerEvent::Context {
            session_id: id.into(),
            remaining_seconds: 3600,
            turns: 1,
            active: true,
            message: String::new(),
        };
        let reset = |id: &str| WorkerEvent::ContextReset {
            session_id: id.into(),
        };
        app.handle(context("restaurada"), now);
        assert!(app.context_reset_at.is_none());
        app.handle(context("nova"), now);
        app.handle(reset("antiga"), now);
        assert!(app.context_reset_at.is_none());
        app.handle(reset("nova"), now);
        assert_eq!(app.context_reset_at, Some(now));
        app.handle(context("nova"), now + Duration::from_secs(3));
        app.handle(reset("nova"), now + Duration::from_secs(7));
        app.tick(now + Duration::from_secs(7));
        assert_eq!(app.context_reset_at, Some(now));
        app.tick(now + Duration::from_secs(8));
        assert!(app.context_reset_at.is_none());
        assert_eq!(app.context_session_id, "nova");
        assert_eq!(app.context_remaining_seconds, 3600);
        app.handle(reset("nova"), now + Duration::from_secs(9));
        assert!(app.context_reset_at.is_none());
        app.handle(context("outra"), now + Duration::from_secs(10));
        app.handle(reset("outra"), now + Duration::from_secs(10));
        assert!(app.context_reset_at.is_some());
    }

    #[test]
    fn context_survives_new_capture_and_microphone_recovery_until_backend_expires_it() {
        let mut app = ready_speech_app();
        let now = Instant::now();
        app.streaming = true;
        app.handle(
            WorkerEvent::Context {
                session_id: "conversa-persistida".into(),
                remaining_seconds: 1800,
                turns: 7,
                active: true,
                message: String::new(),
            },
            now,
        );
        app.handle(
            WorkerEvent::TurnStarted {
                id: 1,
                trigger: "wake".into(),
            },
            now,
        );
        app.handle(
            WorkerEvent::Conversation {
                id: 1,
                remaining_seconds: 0,
            },
            now,
        );
        app.handle(
            WorkerEvent::TurnStarted {
                id: 0,
                trigger: "followup".into(),
            },
            now,
        );
        app.handle(
            WorkerEvent::MicrophoneState {
                recovering: true,
                device: "test".into(),
                message: "Reconectando".into(),
            },
            now,
        );
        assert_eq!(app.context_session_id, "conversa-persistida");
        assert_eq!(app.context_remaining_seconds, 1800);
        assert_eq!(app.context_turns, 7);
        assert!(app.context_active);
        assert_eq!(app.detections, 1);
        app.handle(
            WorkerEvent::Context {
                session_id: String::new(),
                remaining_seconds: 0,
                turns: 0,
                active: false,
                message: "A conversa segue apenas em RAM.".into(),
            },
            now,
        );
        assert!(!app.context_active);
        assert!(app.context_was_active);
        assert!(app.context_session_id.is_empty());
        assert!(app.context_message.contains("RAM"));
        assert!(!app.error);
        assert_eq!(app.speech_phase, TranscriptionPhase::Capturing);
    }

    #[test]
    fn speaker_identity_resets_each_turn_and_ignores_results_from_old_turns() {
        for streaming in [false, true] {
            let mut app = ready_speech_app();
            let now = Instant::now();
            app.streaming = streaming;
            let start = |app: &mut App, id| {
                if streaming {
                    app.handle(
                        WorkerEvent::TurnStarted {
                            id,
                            trigger: "wake".into(),
                        },
                        now,
                    );
                } else {
                    app.on_wake(now);
                }
            };
            let identity = |id, phase, speaker_id: &str, message: &str| WorkerEvent::Speaker {
                id,
                phase,
                speaker_id: speaker_id.into(),
                message: message.into(),
            };
            start(&mut app, 1);
            app.handle(identity(1, SpeakerPhase::Known, "alex", ""), now);
            assert_eq!(app.speaker_phase, SpeakerPhase::Known);
            assert_eq!(app.speaker_id, "alex");
            start(&mut app, 2);
            assert_eq!(app.speaker_phase, SpeakerPhase::Idle);
            assert!(app.speaker_id.is_empty());
            app.handle(identity(1, SpeakerPhase::Known, "alex", ""), now);
            assert_eq!(app.speaker_phase, SpeakerPhase::Idle);
            app.handle(identity(2, SpeakerPhase::Identifying, "", ""), now);
            app.handle(identity(2, SpeakerPhase::Unknown, "speaker_0", ""), now);
            assert_eq!(app.speaker_phase, SpeakerPhase::Unknown);
            assert_eq!(app.speaker_id, "speaker_0");
            app.listening = true;
            app.handle(
                identity(2, SpeakerPhase::Error, "", "Serviço sem conexão"),
                now,
            );
            assert_eq!(app.speaker_phase, SpeakerPhase::Error);
            assert!(app.speaker_id.is_empty());
            assert_eq!(app.speaker_message, "Serviço sem conexão");
            assert!(!app.error);
            assert!(app.listening);
            assert_eq!(app.speech_phase, TranscriptionPhase::Capturing);
            app.handle(identity(2, SpeakerPhase::Identifying, "", ""), now);
            app.handle(
                WorkerEvent::MicrophoneState {
                    recovering: true,
                    message: "Reconectando".into(),
                    device: "Microfone".into(),
                },
                now,
            );
            assert_eq!(app.speaker_phase, SpeakerPhase::Idle);
            assert!(app.speaker_id.is_empty());
            assert!(app.speaker_message.is_empty());
        }
    }

    #[test]
    fn microphone_reconnect_preserves_answer_and_voice_error_without_triggering_old_watchdog() {
        let mut app = ready_speech_app();
        let now = Instant::now();
        app.on_wake(now);
        app.handle(
            speech_event(1, TranscriptionPhase::Done, "Quanto é 23 + 48 x 13?"),
            now,
        );
        app.handle(answer_event(1, AnswerPhase::Done, "647."), now);
        app.handle(
            WorkerEvent::Voice {
                id: 1,
                phase: VoicePhase::Error,
                message: "Saída do Windows está muda".into(),
            },
            now,
        );
        app.handle(
            WorkerEvent::Frame {
                level_db: -20.0,
                score: None,
                sequence: 10,
            },
            now,
        );
        let state = |recovering| WorkerEvent::MicrophoneState {
            recovering,
            message: "Reconectando microfone…".into(),
            device: "PulseAudio".into(),
        };
        app.handle(state(true), now + Duration::from_secs(2));
        app.tick(now + Duration::from_secs(6));
        assert!(!app.error);
        assert!(!app.listening);
        assert!(app.microphone_recovering);
        assert_eq!(app.answer_text, "647.");
        assert_eq!(app.voice_phase, VoicePhase::Error);
        app.handle(state(false), now + Duration::from_secs(7));
        app.tick(now + Duration::from_secs(7));
        assert!(!app.error);
        assert!(!app.listening);
        app.handle(
            WorkerEvent::Frame {
                level_db: -22.0,
                score: None,
                sequence: 11,
            },
            now + Duration::from_secs(7),
        );
        assert!(app.listening);
        assert!(!app.microphone_recovering);
        assert_eq!(app.answer_text, "647.");
        app.on_wake(now + Duration::from_secs(8));
        assert_eq!(app.speech_phase, TranscriptionPhase::Capturing);
        assert_eq!(app.voice_phase, VoicePhase::Idle);
    }

    #[test]
    fn microphone_recovery_does_not_hide_a_hung_backend_forever() {
        let mut app = ready_speech_app();
        let now = Instant::now();
        for seconds in [0, 5, 10] {
            app.handle(
                WorkerEvent::MicrophoneState {
                    recovering: true,
                    message: "Reconectando".into(),
                    device: "test".into(),
                },
                now + Duration::from_secs(seconds),
            );
        }
        app.tick(now + Duration::from_secs(16));
        assert!(app.error);
        assert!(app.detail.contains("15 s"));
    }

    #[test]
    fn voice_failure_preserves_answer_and_old_or_cancelled_voice_cannot_restart() {
        let mut app = ready_speech_app();
        let now = Instant::now();
        let voice = |id, phase| WorkerEvent::Voice {
            id,
            phase,
            message: "Saída indisponível".into(),
        };
        app.on_wake(now);
        app.handle(
            speech_event(1, TranscriptionPhase::Done, "Qual a capital?"),
            now,
        );
        app.handle(answer_event(1, AnswerPhase::Done, "Paris."), now);
        app.handle(voice(1, VoicePhase::Generating), now);
        app.handle(voice(1, VoicePhase::Error), now);
        assert!(!app.error);
        assert_eq!(app.answer_text, "Paris.");
        app.handle(voice(1, VoicePhase::Playing), now);
        assert_eq!(app.voice_phase, VoicePhase::Error);
        app.on_wake(now);
        app.handle(voice(1, VoicePhase::Playing), now);
        assert_eq!(app.voice_phase, VoicePhase::Idle);
        app.handle(speech_event(2, TranscriptionPhase::Done, "Olá"), now);
        app.handle(answer_event(2, AnswerPhase::Done, "Oi!"), now);
        app.handle(voice(2, VoicePhase::Generating), now);
        app.handle(voice(2, VoicePhase::Cancelled), now);
        app.handle(voice(2, VoicePhase::Playing), now);
        assert_eq!(app.voice_phase, VoicePhase::Cancelled);
        assert_eq!(app.answer_text, "Oi!");
    }

    #[test]
    fn streaming_plays_partial_answer_and_backend_owns_wake_and_followup_ids() {
        let mut app = ready_speech_app();
        let now = Instant::now();
        app.handle(
            WorkerEvent::PipelineReady {
                streaming: true,
                barge_in: true,
                output_device: "Padrão do Windows".into(),
            },
            now,
        );
        app.on_wake(now);
        assert_eq!(app.detections, 0);
        assert!(matches!(
            app.take_speech_command(),
            Some(WorkerCommand::Wake { .. })
        ));
        app.handle(
            WorkerEvent::TurnStarted {
                id: 1,
                trigger: "wake".into(),
            },
            now,
        );
        app.handle(speech_event(1, TranscriptionPhase::Done, "Explique"), now);
        app.handle(
            answer_event(1, AnswerPhase::Generating, "A primeira parte."),
            now,
        );
        app.handle(
            WorkerEvent::Voice {
                id: 1,
                phase: VoicePhase::Playing,
                message: String::new(),
            },
            now,
        );
        assert_eq!(app.answer_phase, AnswerPhase::Generating);
        assert_eq!(app.voice_phase, VoicePhase::Playing);
        assert!(app.answer_scroll_pending);
        for sequence in 1..=10 {
            app.handle(
                WorkerEvent::Frame {
                    level_db: -20.0,
                    score: Some(0.99),
                    sequence,
                },
                now,
            );
        }
        assert!(matches!(
            app.take_speech_command(),
            Some(WorkerCommand::Wake { .. })
        ));
        assert_eq!(app.detections, 1);
        app.handle(
            WorkerEvent::TurnStarted {
                id: 2,
                trigger: "wake".into(),
            },
            now,
        );
        app.handle(answer_event(1, AnswerPhase::Done, "resposta antiga"), now);
        assert!(app.answer_text.is_empty());
        app.handle(
            WorkerEvent::Conversation {
                id: 2,
                remaining_seconds: 10,
            },
            now,
        );
        assert_eq!(app.conversation_remaining, 10);
        app.handle(
            WorkerEvent::TurnStarted {
                id: 3,
                trigger: "followup".into(),
            },
            now,
        );
        assert_eq!(app.detections, 3);
        assert_eq!(app.conversation_remaining, 0);
        assert!(app.take_speech_command().is_none());
        app.handle(
            WorkerEvent::Conversation {
                id: 2,
                remaining_seconds: 9,
            },
            now,
        );
        assert_eq!(app.conversation_remaining, 0);
    }

    #[test]
    fn streaming_failure_during_audio_releases_voice_state() {
        let mut app = ready_speech_app();
        let now = Instant::now();
        app.streaming = true;
        app.handle(
            WorkerEvent::TurnStarted {
                id: 1,
                trigger: "wake".into(),
            },
            now,
        );
        app.handle(speech_event(1, TranscriptionPhase::Done, "Explique"), now);
        app.handle(
            WorkerEvent::Voice {
                id: 1,
                phase: VoicePhase::Playing,
                message: String::new(),
            },
            now,
        );
        app.handle(answer_event(1, AnswerPhase::Error, "Texto parcial"), now);
        assert_eq!(app.voice_phase, VoicePhase::Cancelled);
        assert_eq!(app.answer_text, "Texto parcial");
        assert!(!app.error);
    }

    #[test]
    fn waiting_voice_can_play_before_answer_without_reactivating_microphone() {
        let mut app = ready_speech_app();
        let now = Instant::now();
        app.on_wake(now);
        app.handle(speech_event(1, TranscriptionPhase::Done, "Olá"), now);
        assert_eq!(app.answer_phase, AnswerPhase::Generating);
        app.handle(
            WorkerEvent::Voice {
                id: 1,
                phase: VoicePhase::Waiting,
                message: "Hmm…".into(),
            },
            now,
        );
        assert_eq!(app.voice_phase, VoicePhase::Waiting);
        for sequence in 1..=10 {
            app.handle(
                WorkerEvent::Frame {
                    level_db: -20.0,
                    score: Some(0.99),
                    sequence,
                },
                now,
            );
        }
        assert_eq!(app.detections, 1);
        assert_eq!(app.level_db, -20.0);
        app.handle(
            WorkerEvent::Voice {
                id: 1,
                phase: VoicePhase::Cancelled,
                message: String::new(),
            },
            now,
        );
        app.handle(answer_event(1, AnswerPhase::Done, "Oi!"), now);
        app.handle(
            WorkerEvent::Voice {
                id: 1,
                phase: VoicePhase::Playing,
                message: String::new(),
            },
            now,
        );
        assert_eq!(app.voice_phase, VoicePhase::Cancelled);
        assert_eq!(app.answer_text, "Oi!");
    }

    #[test]
    fn voice_playback_blocks_wake_but_keeps_audio_meter_alive() {
        let mut app = ready_speech_app();
        let now = Instant::now();
        app.on_wake(now);
        app.handle(speech_event(1, TranscriptionPhase::Done, "Oi"), now);
        app.handle(answer_event(1, AnswerPhase::Done, "Olá"), now);
        app.handle(
            WorkerEvent::Voice {
                id: 1,
                phase: VoicePhase::Playing,
                message: String::new(),
            },
            now,
        );
        for sequence in 1..=10 {
            app.handle(
                WorkerEvent::Frame {
                    level_db: -20.0,
                    score: Some(0.99),
                    sequence,
                },
                now,
            );
        }
        assert_eq!(app.detections, 1);
        assert!(app.listening);
        assert_eq!(app.level_db, -20.0);
        for flag in [
            "--no-voice",
            "--no-answer",
            "--no-transcription",
            "--collect",
            "--demo",
        ] {
            let mut app = App::new(&Args::parse_from(["xupon", flag]));
            assert!(!app.voice_enabled);
            app.answer_phase = AnswerPhase::Done;
            app.handle(
                WorkerEvent::Voice {
                    id: 0,
                    phase: VoicePhase::Playing,
                    message: String::new(),
                },
                now,
            );
            assert_eq!(app.voice_phase, VoicePhase::Idle);
        }
    }

    #[test]
    fn answers_only_final_text_and_ignores_duplicates_and_old_activations() {
        let mut app = ready_speech_app();
        let now = Instant::now();
        app.on_wake(now);
        app.handle(
            speech_event(1, TranscriptionPhase::Capturing, "Qual a capital"),
            now,
        );
        assert_eq!(app.answer_phase, AnswerPhase::Idle);
        app.handle(
            speech_event(1, TranscriptionPhase::Done, "Qual a capital da França?"),
            now,
        );
        assert_eq!(app.answer_phase, AnswerPhase::Generating);
        assert!(!app.speech_busy());
        app.handle(answer_event(1, AnswerPhase::Done, "Paris."), now);
        assert_eq!(app.answer_text, "Paris.");
        assert_eq!(app.transcript, "Qual a capital da França?");
        assert!(app.answer_scroll_pending);
        app.handle(speech_event(1, TranscriptionPhase::Done, "duplicado"), now);
        app.handle(answer_event(1, AnswerPhase::Generating, ""), now);
        assert_eq!(app.answer_phase, AnswerPhase::Done);
        assert_eq!(app.answer_text, "Paris.");
        app.on_wake(now + Duration::from_secs(3));
        app.handle(answer_event(1, AnswerPhase::Done, "atrasado"), now);
        assert_eq!(app.answer_phase, AnswerPhase::Idle);
        assert!(app.answer_text.is_empty());
        app.handle(speech_event(2, TranscriptionPhase::Done, "  "), now);
        assert_eq!(app.answer_phase, AnswerPhase::Idle);
    }

    #[test]
    fn answer_timeout_and_api_failure_keep_microphone_available() {
        let mut app = ready_speech_app();
        let now = Instant::now();
        app.on_wake(now);
        app.handle(speech_event(1, TranscriptionPhase::Done, "Olá"), now);
        app.handle(
            WorkerEvent::Voice {
                id: 1,
                phase: VoicePhase::Waiting,
                message: "Hmm…".into(),
            },
            now,
        );
        let later = now + Duration::from_secs(60);
        app.handle(
            WorkerEvent::Frame {
                level_db: -20.0,
                score: None,
                sequence: 100,
            },
            later,
        );
        app.tick(later);
        assert_eq!(app.answer_phase, AnswerPhase::Error);
        assert_eq!(app.voice_phase, VoicePhase::Cancelled);
        assert!(app.listening && !app.error);
        assert_eq!(app.transcript, "Olá");
        app.handle(answer_event(1, AnswerPhase::Done, "muito atrasado"), later);
        assert_eq!(app.answer_phase, AnswerPhase::Error);
        app.on_wake(later);
        app.handle(
            speech_event(2, TranscriptionPhase::Done, "Olá novamente"),
            later,
        );
        app.handle(
            WorkerEvent::Voice {
                id: 2,
                phase: VoicePhase::Waiting,
                message: "Hmm…".into(),
            },
            later,
        );
        app.handle(
            WorkerEvent::Answer {
                id: 2,
                phase: AnswerPhase::Error,
                text: String::new(),
                message: "Sem conexão".into(),
            },
            later,
        );
        assert!(!app.error);
        assert_eq!(app.voice_phase, VoicePhase::Cancelled);
        assert_eq!(app.answer_message, "Sem conexão");
        app.on_wake(later);
        assert_eq!(app.answer_phase, AnswerPhase::Idle);
    }

    #[test]
    fn answer_is_disabled_in_transcription_only_local_collection_and_demo_modes() {
        for flag in ["--no-answer", "--no-transcription", "--collect", "--demo"] {
            let mut app = App::new(&Args::parse_from(["xupon", flag]));
            assert!(!app.answer_enabled);
            app.speech_phase = TranscriptionPhase::Capturing;
            app.handle(
                speech_event(0, TranscriptionPhase::Done, "Olá"),
                Instant::now(),
            );
            app.handle(
                answer_event(0, AnswerPhase::Done, "Não deve aparecer"),
                Instant::now(),
            );
            assert_eq!(app.answer_phase, AnswerPhase::Idle);
            assert!(app.answer_text.is_empty());
        }
    }

    #[test]
    fn waiting_beep_coalesces_requests_and_enforces_3500_ms_at_playback() {
        let mut app = ready_speech_app();
        let now = Instant::now();
        app.on_wake(now);
        let event = serde_json::from_str(
            r#"{"event":"waiting_beep","id":1,"reason":"Pausa sem fala · 512ms"}"#,
        )
        .unwrap();
        app.handle(event, now);
        app.handle(waiting_beep_event(1), now);
        assert!(app.take_waiting_beep(now).is_some());
        assert!(app.take_waiting_beep(now).is_none());
        for millis in [0, 500, 1000, 1500, 3000, 3499] {
            let later = now + Duration::from_millis(millis);
            app.handle(waiting_beep_event(1), later);
            assert!(app.take_waiting_beep(later).is_none());
        }
        let later = now + Duration::from_millis(3500);
        app.handle(waiting_beep_event(1), later);
        assert!(app.take_waiting_beep(later).is_some());
    }

    #[test]
    fn waiting_beep_ignores_stale_ids_and_keeps_cooldown_across_activations() {
        let mut app = ready_speech_app();
        let now = Instant::now();
        app.on_wake(now);
        app.handle(waiting_beep_event(99), now);
        assert!(app.take_waiting_beep(now).is_none());
        app.handle(waiting_beep_event(1), now);
        assert!(app.take_waiting_beep(now).is_some());
        app.handle(waiting_beep_event(1), now);
        app.on_wake(now + Duration::from_millis(800));
        assert!(
            app.take_waiting_beep(now + Duration::from_millis(800))
                .is_none()
        );

        let early = now + Duration::from_millis(3499);
        app.handle(waiting_beep_event(2), early);
        assert!(app.take_waiting_beep(early).is_none());
        let ready = now + Duration::from_millis(3500);
        app.handle(waiting_beep_event(1), ready);
        assert!(app.take_waiting_beep(ready).is_none());
        app.handle(waiting_beep_event(2), ready);
        assert!(app.take_waiting_beep(ready).is_some());
    }

    #[test]
    fn waiting_beep_is_discarded_if_capture_finishes_or_fails_before_playback() {
        for phase in [
            TranscriptionPhase::Transcribing,
            TranscriptionPhase::Done,
            TranscriptionPhase::Error,
        ] {
            let mut app = ready_speech_app();
            let now = Instant::now();
            app.on_wake(now);
            app.handle(waiting_beep_event(1), now);
            app.handle(speech_event(1, phase, ""), now);
            assert!(app.take_waiting_beep(now).is_none());
            app.handle(waiting_beep_event(1), now);
            assert!(app.take_waiting_beep(now).is_none());
        }
    }

    #[test]
    fn chime_reason_is_shown_only_after_playback_and_ignores_old_activations() {
        let mut app = ready_speech_app();
        let now = Instant::now();
        app.on_wake(now);
        app.handle(waiting_beep_event(1), now);
        let reason = app.take_waiting_beep(now).unwrap();
        assert_eq!(reason, "Pausa sem fala · 512ms");
        assert!(app.last_chime_reason.is_none());
        // O resultado final pode chegar enquanto o som ainda está terminando.
        app.handle(
            speech_event(1, TranscriptionPhase::Done, "Acenda a luz."),
            now,
        );
        app.handle(WorkerEvent::ChimePlayed { id: 1, reason }, now);
        assert_eq!(
            app.last_chime_reason.as_deref(),
            Some("Pausa sem fala · 512ms")
        );
        assert_eq!(app.speech_phase, TranscriptionPhase::Done);
        app.on_wake(now + Duration::from_secs(4));
        assert!(app.last_chime_reason.is_none());
        app.handle(
            WorkerEvent::ChimePlayed {
                id: 1,
                reason: "atrasado".into(),
            },
            now,
        );
        assert!(app.last_chime_reason.is_none());
    }

    #[test]
    fn wake_starts_one_capture_at_the_confirmed_frame_and_displays_its_result() {
        let mut app = ready_speech_app();
        let now = Instant::now();
        for sequence in 1..=3 {
            app.handle(
                WorkerEvent::Frame {
                    level_db: -20.0,
                    score: Some(0.95),
                    sequence,
                },
                now,
            );
        }
        assert!(matches!(
            app.take_speech_command(),
            Some(WorkerCommand::Transcribe {
                id: 1,
                after_frame: 3
            })
        ));
        assert!(app.take_speech_command().is_none());
        assert!(app.speech_busy());
        for sequence in 4..=12 {
            app.handle(
                WorkerEvent::Frame {
                    level_db: -20.0,
                    score: Some(0.95),
                    sequence,
                },
                now + Duration::from_secs(3),
            );
        }
        assert_eq!(app.detections, 1);
        app.handle(
            speech_event(1, TranscriptionPhase::Capturing, "Acenda a"),
            now,
        );
        assert_eq!(app.transcript, "Acenda a");
        app.handle(
            speech_event(1, TranscriptionPhase::Transcribing, "Acenda a luz"),
            now,
        );
        assert!(app.speech_busy());
        app.handle(
            speech_event(999, TranscriptionPhase::Done, "resposta antiga"),
            now,
        );
        assert_eq!(app.transcript, "Acenda a luz");
        app.handle(
            speech_event(1, TranscriptionPhase::Done, "Acenda a luz."),
            now,
        );
        assert!(!app.speech_busy());
        assert_eq!(app.transcript, "Acenda a luz.");
        app.handle(speech_event(1, TranscriptionPhase::Capturing, ""), now);
        assert_eq!(app.speech_phase, TranscriptionPhase::Done);
    }

    #[test]
    fn cloud_error_allows_a_new_activation_and_offline_mode_never_uploads() {
        let mut app = ready_speech_app();
        let now = Instant::now();
        for sequence in 1..=3 {
            app.handle(
                WorkerEvent::Frame {
                    level_db: -20.0,
                    score: Some(0.95),
                    sequence,
                },
                now,
            );
        }
        app.take_speech_command();
        app.handle(speech_event(1, TranscriptionPhase::Error, ""), now);
        assert!(!app.error);
        assert!(!app.speech_busy());
        app.handle(
            WorkerEvent::Frame {
                level_db: -60.0,
                score: Some(0.0),
                sequence: 4,
            },
            now,
        );
        for sequence in 5..=7 {
            app.handle(
                WorkerEvent::Frame {
                    level_db: -20.0,
                    score: Some(0.95),
                    sequence,
                },
                now + Duration::from_secs(3),
            );
        }
        assert!(matches!(
            app.take_speech_command(),
            Some(WorkerCommand::Transcribe {
                id: 2,
                after_frame: 7
            })
        ));
        let mut offline = App::new(&Args::parse_from(["xupon", "--no-transcription"]));
        offline.speech_ready = true;
        offline.on_wake(now);
        assert_eq!(offline.detections, 1);
        assert!(offline.take_speech_command().is_none());
    }

    #[test]
    fn playback_waits_for_saved_sample_and_does_not_toggle_twice() {
        let mut app = App::new(&Args::parse_from(["xupon", "--collect"]));
        let now = Instant::now();
        let c = app.collection.as_mut().unwrap();
        c.ready = true;
        c.recording_since = Some(now);
        assert!(matches!(
            app.collection_command(Action::ToggleRecording),
            Some(WorkerCommand::Stop)
        ));
        for _ in 0..2 {
            assert!(app.collection_command(Action::PlayLast).is_none());
        }
        app.handle(
            WorkerEvent::Notice {
                message: "Amostra salva".into(),
                error: false,
            },
            now,
        );
        app.handle(
            WorkerEvent::CaptureState {
                recording: false,
                device: "test".into(),
            },
            now,
        );
        assert!(app.collection.as_mut().unwrap().saved_playback().is_none());
        app.handle(
            WorkerEvent::CollectionState {
                samples: vec![crate::collection::Sample {
                    name: "nova.wav".into(),
                    duration: 1.0,
                }],
                undo: Some("nova.wav".into()),
                directory: "test".into(),
            },
            now,
        );
        assert!(
            matches!(app.collection.as_mut().unwrap().saved_playback(), Some(WorkerCommand::Play { name }) if name == "nova.wav")
        );
        assert!(app.collection.as_mut().unwrap().saved_playback().is_none());
    }

    #[test]
    fn failed_save_does_not_play_previous_sample_and_blocked_playback_explains_why() {
        let mut app = App::new(&Args::parse_from(["xupon", "--collect"]));
        let now = Instant::now();
        app.handle(
            WorkerEvent::CollectionState {
                samples: vec![],
                undo: None,
                directory: "test".into(),
            },
            now,
        );
        assert!(app.collection_command(Action::PlayLast).is_none());
        assert!(app.detail.contains("Nenhuma gravação"));
        let c = app.collection.as_mut().unwrap();
        c.samples.push(crate::collection::Sample {
            name: "antiga.wav".into(),
            duration: 1.0,
        });
        c.recording_since = Some(now);
        assert!(app.collection_command(Action::PlayLast).is_none());
        assert!(app.detail.contains("parar e salvar"));
        app.collection_command(Action::ToggleRecording);
        app.collection_command(Action::PlayLast);
        app.handle(
            WorkerEvent::CaptureState {
                recording: false,
                device: "test".into(),
            },
            now,
        );
        app.handle(
            WorkerEvent::CollectionState {
                samples: vec![crate::collection::Sample {
                    name: "antiga.wav".into(),
                    duration: 1.0,
                }],
                undo: None,
                directory: "test".into(),
            },
            now,
        );
        assert!(app.collection.as_mut().unwrap().saved_playback().is_none());
        app.handle(
            WorkerEvent::Notice {
                message: "Gravação muito curta".into(),
                error: true,
            },
            now,
        );
        assert!(app.collection.as_mut().unwrap().saved_playback().is_none());
    }

    #[test]
    fn no_model_cannot_activate_and_stale_audio_stops_listening() {
        let mut app = App::new(&Args::parse_from(["xupon"]));
        let now = Instant::now();
        app.handle(
            WorkerEvent::Ready {
                device: "test".into(),
                model_loaded: false,
                model_issue: Some("Modelo ausente".into()),
            },
            now,
        );
        for _ in 0..3 {
            app.handle(
                WorkerEvent::Frame {
                    sequence: 0,
                    level_db: -20.0,
                    score: Some(0.9),
                },
                now,
            );
        }
        assert!(app.listening);
        assert_eq!(app.detections, 0);
        app.tick(now + Duration::from_secs(6));
        assert!(app.error);
        assert!(!app.listening);
        app.handle(
            WorkerEvent::Frame {
                sequence: 0,
                level_db: -20.0,
                score: Some(0.9),
            },
            now,
        );
        assert!(!app.listening);
    }

    #[test]
    fn prediction_drives_action_and_confirmation_expires() {
        let mut app = App::new(&Args::parse_from(["xupon"]));
        let now = Instant::now();
        app.handle(
            WorkerEvent::Ready {
                device: "test".into(),
                model_loaded: true,
                model_issue: None,
            },
            now,
        );
        assert!(!app.listening);
        for _ in 0..3 {
            app.handle(
                WorkerEvent::Frame {
                    sequence: 0,
                    level_db: -20.0,
                    score: Some(0.9),
                },
                now,
            );
        }
        assert_eq!(app.detections, 1);
        assert!(app.confirming(now));
        assert!(!app.confirming(now + Duration::from_secs(2)));
    }

    #[test]
    fn live_threshold_adjustment_and_missing_scores_restart_confirmation() {
        let mut app = App::new(&Args::parse_from(["xupon"]));
        let now = Instant::now();
        app.handle(
            WorkerEvent::Ready {
                device: "test".into(),
                model_loaded: true,
                model_issue: None,
            },
            now,
        );
        for score in [0.79, 0.79, 0.79] {
            app.handle(
                WorkerEvent::Frame {
                    sequence: 0,
                    level_db: -20.0,
                    score: Some(score),
                },
                now,
            );
        }
        assert_eq!(app.detections, 0);
        app.adjust_threshold(false);
        assert_eq!(app.threshold(), 0.79);
        for score in [Some(0.79), Some(0.79), None, Some(0.79), Some(0.79)] {
            app.handle(
                WorkerEvent::Frame {
                    sequence: 0,
                    level_db: -20.0,
                    score,
                },
                now,
            );
        }
        assert_eq!(app.detections, 0);
        app.handle(
            WorkerEvent::Frame {
                sequence: 0,
                level_db: -20.0,
                score: Some(0.79),
            },
            now,
        );
        assert_eq!(app.detections, 1);
        app.fail("Microfone desconectado".into());
        app.adjust_threshold(true);
        assert_eq!(app.detail, "Microfone desconectado");
        assert_eq!(app.threshold(), 0.79);
    }
}
