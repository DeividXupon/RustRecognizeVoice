use crate::cli::Args;
use anyhow::{Context, Result, bail};
use serde::{Deserialize, Serialize};
use std::{
    fs::{self, OpenOptions},
    io::{BufRead, BufReader, Write},
    path::PathBuf,
    process::{Child, Command, Stdio},
    sync::mpsc::{self, Receiver},
    thread,
    time::{Duration, Instant},
};

const SCRIPT: &str = include_str!("../python/worker.py");
const COLLECTOR: &str = include_str!("../python/collector.py");
const TRANSCRIPTION: &str = include_str!("../python/transcription.py");
const ELEVEN_STT: &str = include_str!("../python/eleven_stt.py");
const NOTIFICATION: &str = include_str!("../python/notification.py");
const ANSWERS: &str = include_str!("../python/answers.py");
const PLAYBACK: &str = include_str!("../python/playback.py");
const TTS: &str = include_str!("../python/tts.py");
const WAITING_AUDIO: &str = include_str!("../python/waiting_audio.py");
const ERROR_AUDIO: &str = include_str!("../python/error_audio.py");
const PEOPLE: &str = include_str!("../python/people.py");
const PEOPLE_WORKFLOW: &str = include_str!("../python/people_workflow.py");
const NTFY_ONBOARDING: &str = include_str!("../python/ntfy_onboarding.py");
const CALENDAR_REMINDERS: &str = include_str!("../python/calendar_reminders.py");
const NTFY_SETTINGS: &str = include_str!("../python/ntfy_settings.py");
const MICROPHONE: &str = include_str!("../python/microphone.py");
const REACTIONS: &str = include_str!("../python/reactions.py");
const PIPELINE: &str = include_str!("../python/pipeline.py");
const STREAMING: &str = include_str!("../python/streaming.py");
const CLOUD_AUTH: &str = include_str!("../python/cloud_auth.py");
const SMART_TURN: &str = include_str!("../python/smart_turn.py");
const AUDIO_HOST: &str = include_str!("../python/audio_host.py");
const SPEAKERS: &str = include_str!("../python/speakers.py");
const CONVERSATION_MEMORY: &str = include_str!("../python/conversation_memory.py");
const OPENCODE_RESEARCH: &str = include_str!("../python/opencode_research.py");
const RESEARCH_ROUTING: &str = include_str!("../python/research_routing.py");
const WEATHER: &str = include_str!("../python/weather.py");
const CALENDAR_SERVICE: &str = include_str!("../python/calendar_service.py");
const PLAY_TV: &str = include_str!("../python/play_tv.py");
const OPENCODE_PLAY_TV: &str = include_str!("../python/opencode_play_tv.py");

#[derive(Serialize)]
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
    Start,
    Stop,
    DeleteLast,
    Play {
        name: String,
    },
    StopPlayback,
    StopSpeaking,
    List,
    Shutdown,
    Transcribe {
        id: u64,
        after_frame: u64,
    },
    Wake {
        after_frame: u64,
    },
    WaitingChime {
        id: u64,
        reason: String,
    },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TranscriptionPhase {
    Idle,
    Capturing,
    Transcribing,
    Done,
    Error,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AnswerPhase {
    Idle,
    Generating,
    Done,
    Error,
}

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

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SpeakerPhase {
    Idle,
    Identifying,
    Known,
    Unknown,
    Error,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ResearchPhase {
    Searching,
    Done,
    Error,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ResearchSource {
    pub title: String,
    pub url: String,
}

#[derive(Debug, Deserialize)]
#[serde(tag = "event", rename_all = "snake_case")]
pub enum WorkerEvent {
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
    CollectionState {
        samples: Vec<crate::collection::Sample>,
        undo: Option<String>,
        directory: String,
    },
    CaptureState {
        recording: bool,
        device: String,
    },
    PlaybackState {
        playing: Option<String>,
    },
    Notice {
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
        sequence: u64,
    },
    MicrophoneState {
        recovering: bool,
        message: String,
        device: String,
    },
    SpeechReady {
        project: Option<String>,
        issue: Option<String>,
        #[serde(default)]
        provider: Option<String>,
        #[serde(default)]
        model: Option<String>,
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
    Research {
        id: u64,
        phase: ResearchPhase,
        #[serde(default)]
        tool: String,
        #[serde(default)]
        query: String,
        #[serde(default)]
        message: String,
        #[serde(default)]
        sources: Vec<ResearchSource>,
    },
    Voice {
        id: u64,
        phase: VoicePhase,
        #[serde(default)]
        message: String,
    },
    VoiceLevel {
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
    Transcription {
        id: u64,
        phase: TranscriptionPhase,
        #[serde(default)]
        text: String,
        #[serde(default)]
        message: String,
        #[serde(default)]
        elapsed_ms: u64,
        #[serde(default)]
        silence_ms: u64,
    },
    Error {
        message: String,
    },
}

pub struct Worker {
    child: Child,
    snapshot: PathBuf,
    pub events: Receiver<WorkerEvent>,
}

fn python(args: &Args) -> PathBuf {
    args.python.clone().unwrap_or_else(|| {
        let local = if cfg!(windows) {
            ".venv/Scripts/python.exe"
        } else {
            ".venv/bin/python"
        };
        if std::path::Path::new(local).is_file() {
            PathBuf::from(local)
        } else {
            PathBuf::from(if cfg!(windows) { "python" } else { "python3" })
        }
    })
}

impl Worker {
    pub fn start(args: &Args) -> Result<Self> {
        fs::create_dir_all("logs")?;
        let log = OpenOptions::new()
            .create(true)
            .append(true)
            .open("logs/worker.log")?;
        let mut command = Command::new(python(args));
        // Os módulos continuam embutidos no executável, mas são materializados por
        // processo: -c pode ultrapassar MAX_ARG_STRLEN ao incluir o pipeline completo.
        let snapshot = std::env::current_dir()?
            .join(".runtime/worker")
            .join(format!(
                "{}-{}",
                std::process::id(),
                std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)?
                    .as_nanos()
            ));
        fs::create_dir_all(&snapshot)?;
        for (name, source) in [
            ("worker", SCRIPT),
            ("collector", COLLECTOR),
            ("transcription", TRANSCRIPTION),
            ("eleven_stt", ELEVEN_STT),
            ("notification", NOTIFICATION),
            ("answers", ANSWERS),
            ("playback", PLAYBACK),
            ("tts", TTS),
            ("waiting_audio", WAITING_AUDIO),
            ("error_audio", ERROR_AUDIO),
            ("people", PEOPLE),
            ("people_workflow", PEOPLE_WORKFLOW),
            ("ntfy_onboarding", NTFY_ONBOARDING),
            ("calendar_reminders", CALENDAR_REMINDERS),
            ("ntfy_settings", NTFY_SETTINGS),
            ("microphone", MICROPHONE),
            ("reactions", REACTIONS),
            ("pipeline", PIPELINE),
            ("streaming", STREAMING),
            ("cloud_auth", CLOUD_AUTH),
            ("smart_turn", SMART_TURN),
            ("audio_host", AUDIO_HOST),
            ("speakers", SPEAKERS),
            ("conversation_memory", CONVERSATION_MEMORY),
            ("opencode_research", OPENCODE_RESEARCH),
            ("research_routing", RESEARCH_ROUTING),
            ("weather", WEATHER),
            ("calendar_service", CALENDAR_SERVICE),
            ("play_tv", PLAY_TV),
            ("opencode_play_tv", OPENCODE_PLAY_TV),
        ] {
            fs::write(snapshot.join(format!("{name}.py")), source)?;
        }
        command.arg("-u").arg(snapshot.join(if args.collect {
            "collector.py"
        } else {
            "worker.py"
        }));
        command
            .arg("--playback-backend")
            .arg(&args.playback_backend);
        if args.collect {
            command.arg("--samples-dir").arg(&args.samples_dir);
        } else {
            command
                .arg("--model")
                .arg(&args.model)
                .arg("--pipeline")
                .arg(&args.pipeline);
            if args.no_transcription {
                command.arg("--no-transcription");
            }
            if args.no_answer {
                command.arg("--no-answer");
            }
            if args.no_voice {
                command.arg("--no-voice");
            }
            if let Some(project) = &args.cloud_project {
                command.args(["--cloud-project", project]);
            }
        }
        if let Some(device) = args.device {
            command.args(["--device", &device.to_string()]);
        }
        if args.raw_audio {
            command.arg("--raw-audio");
        }
        if args.denoise {
            command.arg("--denoise");
        }
        let mut child = command
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(log)
            .spawn()
            .context(
                "Não foi possível iniciar o Python. Execute scripts/setup.sh ou use --python",
            )?;
        let stdout = child.stdout.take().expect("stdout configurado como pipe");
        let (tx, events) = mpsc::channel();
        thread::spawn(move || {
            let mut reported_error = false;
            for line in BufReader::new(stdout).lines() {
                let message = match line {
                    Ok(line) => match serde_json::from_str::<WorkerEvent>(&line) {
                        Ok(event) => event,
                        Err(error) => WorkerEvent::Error {
                            message: format!(
                                "Resposta inválida do detector: {error}. Consulte logs/worker.log"
                            ),
                        },
                    },
                    Err(error) => WorkerEvent::Error {
                        message: format!("Falha na comunicação com o detector: {error}"),
                    },
                };
                reported_error |=
                    matches!(message, WorkerEvent::Error { .. } | WorkerEvent::Stopped);
                if tx.send(message).is_err() {
                    return;
                }
                if reported_error {
                    break;
                }
            }
            if !reported_error {
                let _ = tx.send(WorkerEvent::Error {
                    message:
                        "O detector encerrou. Consulte logs/worker.log e reinicie o aplicativo."
                            .into(),
                });
            }
        });
        Ok(Self {
            child,
            events,
            snapshot,
        })
    }

    pub fn send(&mut self, command: &WorkerCommand) -> Result<()> {
        let input = self
            .child
            .stdin
            .as_mut()
            .context("O processo de áudio não está disponível")?;
        serde_json::to_writer(&mut *input, command)?;
        input.write_all(b"\n")?;
        input.flush()?;
        Ok(())
    }
}

impl Drop for Worker {
    fn drop(&mut self) {
        let _ = self.send(&WorkerCommand::Shutdown);
        let deadline = Instant::now() + Duration::from_secs(9);
        while Instant::now() < deadline {
            if matches!(self.child.try_wait(), Ok(Some(_))) {
                let _ = fs::remove_dir_all(&self.snapshot);
                return;
            }
            thread::sleep(Duration::from_millis(20));
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
        let _ = fs::remove_dir_all(&self.snapshot);
    }
}

pub fn list_devices(args: &Args) -> Result<()> {
    let script = format!(
        "import sys, types\naudio_host = types.ModuleType('audio_host')\nexec({}, audio_host.__dict__)\nsys.modules['audio_host'] = audio_host\n{}",
        serde_json::to_string(AUDIO_HOST)?,
        SCRIPT
    );
    let status = Command::new(python(args))
        .args([
            "-u",
            "-c",
            &script,
            "--list-devices",
            "--pipeline",
            &args.pipeline,
            "--playback-backend",
            &args.playback_backend,
        ])
        .status()
        .context("Não foi possível iniciar Python; execute scripts/setup.sh")?;
    if !status.success() {
        bail!("Não foi possível listar os microfones");
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn playback_levels_decode_separately_from_microphone_frames() {
        let event = serde_json::from_str::<WorkerEvent>(
            r#"{"event":"voice_level","id":7,"level_db":-18.5,"playing":true}"#,
        )
        .unwrap();
        assert!(
            matches!(event, WorkerEvent::VoiceLevel { id: 7, level_db, playing: true } if level_db == -18.5)
        );
    }

    #[test]
    fn context_events_decode_without_a_runtime_turn_id() {
        let event = serde_json::from_str::<WorkerEvent>(
            r#"{"event":"context","session_id":"persistida","remaining_seconds":1200,"turns":8,"active":true}"#,
        )
        .unwrap();
        assert!(matches!(event, WorkerEvent::Context {
            session_id, remaining_seconds: 1200, turns: 8, active: true, message,
        } if session_id == "persistida" && message.is_empty()));
        let reset =
            serde_json::from_str::<WorkerEvent>(r#"{"event":"context_reset","session_id":"nova"}"#)
                .unwrap();
        assert!(matches!(reset, WorkerEvent::ContextReset { session_id } if session_id == "nova"));
    }

    #[test]
    fn speaker_events_decode_identity_and_optional_fields() {
        let event = serde_json::from_str::<WorkerEvent>(
            r#"{"event":"speaker","id":7,"phase":"known","speaker_id":"alex"}"#,
        )
        .unwrap();
        assert!(matches!(event, WorkerEvent::Speaker {
            id: 7, phase: SpeakerPhase::Known, speaker_id, message,
        } if speaker_id == "alex" && message.is_empty()));

        let event = serde_json::from_str::<WorkerEvent>(
            r#"{"event":"speaker","id":8,"phase":"identifying"}"#,
        )
        .unwrap();
        assert!(matches!(event, WorkerEvent::Speaker {
            id: 8, phase: SpeakerPhase::Identifying, speaker_id, message,
        } if speaker_id.is_empty() && message.is_empty()));
    }
}
