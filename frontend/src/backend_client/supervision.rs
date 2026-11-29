//! Keep diagnostics available even if the voice process fails before it can initialize.

use super::{WorkerEvent, launcher};
use crate::cli::Args;
use anyhow::{Context, Result, ensure};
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

#[derive(Deserialize)]
struct Languages {
    ui_language: String,
    speech_language: String,
}

impl Supervisor {
    /// Start supervision and acquire the installation lease before spawning the voice process.
    pub(super) fn start(args: &Args, snapshot: &launcher::Snapshot) -> Result<Self> {
        static LAUNCH: OnceLock<String> = OnceLock::new();
        let id = snapshot.run_id();
        let launch = LAUNCH.get_or_init(|| id.clone());
        let mode = if args.pipeline == "legacy"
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
        let mut output = BufReader::new(child.stdout.take().context("Storage output unavailable")?);
        let mut line = String::new();
        let startup = output
            .read_line(&mut line)
            .ok()
            .and_then(|_| serde_json::from_str::<Languages>(&line).ok());
        if startup.is_none() {
            drop(child.stdin.take());
            let _ = child.wait();
        }
        ensure!(
            startup.is_some(),
            "{}",
            crate::tr!(
                "Could not open local storage. Check if Xupon is already running and verify the installation settings.",
                "Não foi possível abrir o armazenamento local. Confira se o Xupon já está rodando e verifique as configurações."
            )
        );
        let languages = startup.expect("validated startup reply");
        crate::i18n::set_languages(&languages.ui_language, languages.speech_language)?;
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
    last_heartbeat: Instant,
    ready: bool,
}

impl Signals {
    /// Account for launch flags that bypass the speech provider.
    pub(super) fn new(transcription_disabled: bool) -> Self {
        Self {
            input: false,
            speech: transcription_disabled,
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
