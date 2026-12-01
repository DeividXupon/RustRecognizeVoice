//! Keep diagnostics available even if the voice process fails before it can initialize.

use super::{WorkerEvent, launcher};
use crate::cli::Args;
use anyhow::{Context, Result, bail};
use serde::Deserialize;
use std::{
    io::{BufRead, BufReader, Read, Write},
    process::Stdio,
    sync::{
        OnceLock,
        mpsc::{self, SyncSender},
    },
    thread,
    time::{Duration, Instant},
};

/// Private run command channel. It never accepts stdout or stderr text from the worker.
pub(super) type Events = SyncSender<(&'static str, bool)>;

/// Own the independent SQLite writer for one generation of the worker.
pub(super) struct Supervisor {
    pub id: String,
    pub events: Events,
    thread: Option<thread::JoinHandle<()>>,
}

/// Storage replies with either the effective languages or a startup failure.
#[derive(Deserialize)]
#[serde(untagged)]
enum Startup {
    Ready {
        ui_language: String,
        speech_language: String,
    },
    Failed(StorageFailure),
}

/// Only the private supervisor can report storage failures to the terminal.
#[derive(Deserialize)]
#[serde(tag = "error", rename_all = "snake_case")]
enum StorageFailure {
    UnsupportedSchema { found: i32, supported: i32 },
    InstallationInUse,
    PermissionDenied,
    InvalidData,
    StorageUnavailable { detail: String },
}

impl StorageFailure {
    /// Explain what blocked startup in the terminal's current language.
    fn message(self) -> String {
        match self {
            Self::UnsupportedSchema { found, supported } => crate::trf!(
                "Database format {found}. This Xupon supports up to {supported}. Use a build that supports format {found}.",
                "Banco no formato {found}. Este Xupon aceita até o {supported}. Use uma versão compatível com o formato {found}."
            ),
            Self::InstallationInUse => crate::tr!(
                "Another process is using this installation. Close it and reopen Xupon.",
                "Outro processo está usando esta instalação. Feche-o e abra o Xupon novamente."
            ).into(),
            Self::PermissionDenied => crate::tr!(
                "Permission denied. Check access to the installation files and write access to data/.",
                "Permissão negada. Verifique o acesso aos arquivos da instalação e a permissão de escrita em data/."
            ).into(),
            Self::InvalidData => crate::tr!(
                "Invalid installation data or settings. Check the local configuration and files being imported.",
                "Dados ou configurações inválidos. Verifique a configuração local e os arquivos a importar."
            ).into(),
            Self::StorageUnavailable { detail } => crate::trf!(
                "Could not initialize local storage ({detail}).",
                "Falha ao iniciar o armazenamento local ({detail})."
            ),
        }
    }
}

/// Apply the language reply or report the startup failure before launching the voice process.
pub(super) fn apply_startup_reply(mut output: impl BufRead) -> Result<()> {
    let mut line = String::new();
    output.read_line(&mut line).context(crate::tr!(
        "Could not read the storage startup reply",
        "Falha ao ler a resposta de inicialização do armazenamento"
    ))?;
    let reply: Startup = serde_json::from_str(&line).context(crate::tr!(
        "The storage helper did not return a valid startup reply. Check the Python installation.",
        "O processo de armazenamento não enviou uma resposta válida. Verifique a instalação do Python."
    ))?;
    match reply {
        Startup::Ready {
            ui_language,
            speech_language,
        } => crate::i18n::set_languages(&ui_language, speech_language),
        Startup::Failed(failure) => bail!(failure.message()),
    }
}

impl Supervisor {
    /// Start supervision and acquire the installation lease before spawning the voice process.
    pub(super) fn start(args: &Args, snapshot: &launcher::Snapshot) -> Result<Self> {
        static LAUNCH: OnceLock<String> = OnceLock::new();
        let id = snapshot.run_id();
        let launch = LAUNCH.get_or_init(|| id.clone());
        let mode = if args.text_only
            || args.pipeline == "legacy"
            || args.playback_backend == "pulse"
            || args.device.is_some()
        {
            "legacy"
        } else {
            "streaming"
        };
        let mut child = launcher::command_for(args, snapshot)?
            .args([
                "-u",
                "-m",
                "xupon.bootstrap.supervision",
                &id,
                launch,
                env!("CARGO_PKG_VERSION"),
                mode,
            ])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .context(crate::tr!(
                "Could not start local storage",
                "Não foi possível iniciar o armazenamento local"
            ))?;
        let output = BufReader::new(child.stdout.take().context("Storage output unavailable")?);
        if let Err(error) = apply_startup_reply(output) {
            drop(child.stdin.take());
            let _ = child.wait();
            return Err(error);
        }
        let mut input = child.stdin.take().context("Storage input unavailable")?;
        let (events, queue) = mpsc::sync_channel::<(&'static str, bool)>(32);
        let thread = thread::spawn(move || {
            for (event, final_event) in queue {
                if writeln!(input, "{event}").is_err() || input.flush().is_err() || final_event {
                    break;
                }
            }
            drop(input);
            let _ = child.wait();
        });
        Ok(Self {
            id,
            events,
            thread: Some(thread),
        })
    }

    /// Finish after the voice process exits and wait for the database connection to close.
    pub(super) fn close(&mut self, success: bool) {
        if let Some(thread) = self.thread.take() {
            let _ = self
                .events
                .send((if success { "stopped" } else { "failed" }, true));
            let _ = thread.join();
        }
    }
}

impl Drop for Supervisor {
    fn drop(&mut self) {
        self.close(false);
    }
}

/// Classify worker readiness and actual audio heartbeat before forwarding events to the terminal.
pub(super) struct Signals {
    input: bool,
    speech: bool,
    text_only: bool,
    last_heartbeat: Instant,
    ready: bool,
}

impl Signals {
    /// Account for launch flags that bypass the speech provider.
    pub(super) fn new(transcription_disabled: bool, text_only: bool) -> Self {
        Self {
            input: text_only,
            speech: transcription_disabled,
            text_only,
            last_heartbeat: Instant::now(),
            ready: false,
        }
    }

    /// A settings revision applies only once the receiving child has live input and usable speech.
    pub(super) fn observe(&mut self, event: &WorkerEvent, diagnostics: &Events) {
        match event {
            WorkerEvent::Frame { .. } => {
                self.input = true;
                if self.last_heartbeat.elapsed() >= Duration::from_secs(10) {
                    let _ = diagnostics.try_send(("heartbeat", false));
                    self.last_heartbeat = Instant::now();
                }
            }
            WorkerEvent::SpeechReady { issue, .. } => {
                self.speech = issue.is_none();
                if !self.speech {
                    let _ = diagnostics.try_send(("unready", false));
                }
            }
            WorkerEvent::TextReady { issue } if self.text_only => {
                self.speech = issue.is_none();
                if !self.speech {
                    let _ = diagnostics.try_send(("unready", false));
                }
            }
            WorkerEvent::Error { .. } => {
                let _ = diagnostics.try_send(("failed", false));
            }
            _ => {}
        }
        if self.input && self.speech && !self.ready {
            self.ready = diagnostics.try_send(("ready", false)).is_ok();
        }
    }
}

/// Drain arbitrary stderr privately and record that diagnostics were emitted.
pub(super) fn drain_stderr(mut source: impl Read, events: Events) {
    let mut message = [0; 4096];
    let mut reported = false;
    while let Ok(count) = source.read(&mut message) {
        if count == 0 {
            break;
        }
        if !reported {
            reported = events.try_send(("stderr", false)).is_ok();
        }
    }
}
