//! Typed payloads shared by the Rust terminal and the Python worker JSON protocol.

use serde::{Deserialize, Serialize};

/// A terminal request serialized with the discriminator expected by the worker.
#[derive(Debug, Serialize, Deserialize)]
#[serde(tag = "command", rename_all = "snake_case")]
pub enum WorkerCommand {
    NtfySettings {
        request: u64,
        action: String,
        person_id: String,
    },
    CalendarView {
        request: u64,
        date: String,
    },
    StopSpeaking,
    SubmitText {
        text: String,
    },
    NewSession,
    Shutdown,
    AdjustThreshold {
        increase: bool,
    },
    WaitingChime {
        id: u64,
        reason: String,
    },
}

/// Stages of one capture from microphone input through its terminal transcript.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TranscriptionPhase {
    Idle,
    Capturing,
    Transcribing,
    Done,
    Error,
}

/// Progress and terminal outcomes of reply generation.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AnswerPhase {
    Idle,
    Generating,
    Done,
    Error,
}

/// Published playback state for synthesized speech and local cues.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum VoicePhase {
    Idle,
    Generating,
    Waiting,
    Playing,
    Done,
    Cancelled,
    Error,
}

/// Identification progress and outcome for the current utterance.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SpeakerPhase {
    Idle,
    Identifying,
    Known,
    Unknown,
    Error,
}

/// Progress state shared by research and other feature panels.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ResearchPhase {
    Searching,
    Done,
    Error,
}

/// A displayable citation attached to a completed research result.
#[derive(Debug, Clone, Deserialize)]
pub struct ResearchSource {
    pub title: String,
    pub url: String,
}

/// A decoded worker notification. Turn IDs let the terminal discard obsolete updates.
#[derive(Debug, Deserialize)]
#[serde(tag = "event", rename_all = "snake_case")]
pub enum WorkerEvent {
    Registration {
        id: u64,
        prompt: String,
        #[serde(default)]
        verifying: bool,
    },
    Ntfy {
        id: u64,
        phase: ResearchPhase,
        #[serde(default)]
        message: String,
        data: Option<crate::ntfy::Report>,
    },
    NtfyView {
        request: u64,
        phase: ResearchPhase,
        #[serde(default)]
        message: String,
        data: Option<crate::ntfy::Report>,
    },
    Calendar {
        id: u64,
        phase: ResearchPhase,
        #[serde(default)]
        message: String,
        data: Option<crate::calendar::CalendarReport>,
    },
    CalendarView {
        request: u64,
        phase: ResearchPhase,
        #[serde(default)]
        message: String,
        data: Option<crate::calendar::CalendarReport>,
    },
    Weather {
        id: u64,
        phase: ResearchPhase,
        #[serde(default)]
        message: String,
        data: Option<crate::weather::WeatherReport>,
    },
    PipelineReady {
        streaming: bool,
        barge_in: bool,
        output_device: String,
    },
    WakeModel {
        word: String,
    },
    WakeSettings {
        threshold: f64,
        confirm_frames: u8,
        progress: u8,
    },
    TurnStarted {
        id: u64,
        trigger: String,
    },
    Conversation {
        id: u64,
        remaining_seconds: u16,
    },
    Context {
        session_id: String,
        remaining_seconds: u64,
        turns: u64,
        active: bool,
        #[serde(default)]
        message: String,
    },
    ContextReset {
        session_id: String,
    },
    SessionReset {
        id: u64,
    },
    Notice {
        id: Option<u64>,
        message: String,
        error: bool,
    },
    Stopped,
    Ready {
        device: String,
        model_loaded: bool,
        model_issue: Option<String>,
    },
    Frame {
        level_db: f32,
        score: Option<f32>,
        #[serde(default)]
        // The wire requires a numbered frame even when only rendering its level.
        #[allow(dead_code)]
        sequence: u64,
    },
    MicrophoneState {
        recovering: bool,
        message: String,
        device: String,
    },
    VoicePreparing {
        message: Option<String>,
    },
    SpeechReady {
        project: Option<String>,
        issue: Option<String>,
        #[serde(default)]
        provider: Option<String>,
        #[serde(default)]
        model: Option<String>,
    },
    TextReady {
        issue: Option<String>,
    },
    WaitingBeep {
        id: u64,
        reason: String,
    },
    ChimePlayed {
        id: u64,
        reason: String,
    },
    FarewellStarted {
        id: u64,
        message: String,
    },
    ErrorNotice {
        id: u64,
        playing: bool,
    },
    Answer {
        id: u64,
        phase: AnswerPhase,
        #[serde(default)]
        text: String,
        #[serde(default)]
        message: String,
    },
    Research(ResearchUpdate),
    Voice {
        id: u64,
        phase: VoicePhase,
        #[serde(default)]
        message: String,
    },
    VoiceLevel {
        #[serde(default)]
        expression: Option<String>,
        #[serde(default)]
        reply_timing: Option<ReplyTiming>,
        id: u64,
        level_db: f32,
        playing: bool,
    },
    Speaker {
        id: u64,
        phase: SpeakerPhase,
        #[serde(default)]
        speaker_id: String,
        #[serde(default)]
        message: String,
    },
    Transcription(TranscriptionUpdate),
    Error {
        message: String,
    },
}

/// Audible playback position and synthesized reply duration in milliseconds.
#[derive(Debug, Clone, Copy, Deserialize, PartialEq, Eq)]
pub struct ReplyTiming {
    pub played_ms: u64,
    pub duration_ms: Option<u64>,
}

/// Feature progress with its query, diagnostics and returned sources.
#[derive(Debug, Deserialize)]
pub struct ResearchUpdate {
    pub id: u64,
    pub phase: ResearchPhase,
    #[serde(default)]
    pub query: String,
    #[serde(default)]
    pub message: String,
    #[serde(default)]
    pub sources: Vec<ResearchSource>,
}

/// Capture progress, text and endpoint timing for a single request.
#[derive(Debug, Deserialize)]
pub struct TranscriptionUpdate {
    pub id: u64,
    pub phase: TranscriptionPhase,
    #[serde(default)]
    pub text: String,
    #[serde(default)]
    pub message: String,
    #[serde(default)]
    pub elapsed_ms: u64,
    #[serde(default)]
    pub silence_ms: u64,
}
