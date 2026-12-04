//! Manage the worker subprocess and exchange terminal commands and events.

use crate::cli::Args;
use anyhow::{Context, Result, bail};
use std::{
    io::{BufRead, BufReader, Write},
    process::{Child, Stdio},
    sync::mpsc::{self, Receiver},
    thread,
    time::{Duration, Instant},
};

mod protocol;
mod supervision;
pub use protocol::*;

/// Own child I/O and the channel carrying decoded worker events to the UI.
pub struct Worker {
    child: Child,
    supervisor: supervision::Supervisor,
    _snapshot: launcher::Snapshot,
    pub events: Receiver<WorkerEvent>,
}

mod launcher;
pub(crate) use launcher::{Snapshot, project_root, python_command};

impl Worker {
    /// Launch the selected worker and forward decoded JSON Lines to the UI thread.
    ///
    /// Stderr is drained privately for SQLite diagnostics. If the worker exits before sending a terminal
    /// event, the reader publishes one error so the UI can leave the listening state.
    ///
    /// # Errors
    ///
    /// Propagates storage initialization and worker startup failures.
    pub fn start(args: &Args) -> Result<Self> {
        let (snapshot, mut command) = launcher::prepare(args)?;
        let supervisor = supervision::Supervisor::start(args, &snapshot)?;
        command.env("XUPON_WORKER_RUN_ID", &supervisor.id);
        let mut child = command
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .context(crate::tr!(
                "Could not start Python. Run scripts/setup.sh or set --python.",
                "Não foi possível iniciar o Python. Execute scripts/setup.sh ou use --python"
            ))?;
        let stdout = child.stdout.take().expect("worker stdout is a pipe");
        let stderr = child.stderr.take().expect("worker stderr is a pipe");
        let diagnostics = supervisor.events.clone();
        thread::spawn(move || supervision::drain_stderr(stderr, diagnostics));
        let diagnostics = supervisor.events.clone();
        let mut signals = supervision::Signals::new(args.no_transcription, args.text_only);
        let (tx, events) = mpsc::channel();
        thread::spawn(move || {
            let mut reported_error = false;
            for line in BufReader::new(stdout).lines() {
                let message = match line {
                    Ok(line) => match serde_json::from_str::<WorkerEvent>(&line) {
                        Ok(event) => event,
                        Err(error) => {
                            let _ = diagnostics.try_send(("protocol", false));
                            WorkerEvent::Error {
                                message: crate::trf!(
                                    "Invalid detector response: {error}. See the dashboard.",
                                    "Resposta inválida do detector: {error}. Consulte o painel."
                                ),
                            }
                        }
                    },
                    Err(error) => WorkerEvent::Error {
                        message: crate::trf!(
                            "Could not reach the detector: {error}",
                            "Falha na comunicação com o detector: {error}"
                        ),
                    },
                };
                signals.observe(&message, &diagnostics);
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
                    message: crate::tr!(
                        "The detector exited. Check the dashboard and restart Xupon.",
                        "O detector encerrou. Consulte o painel e reinicie o aplicativo."
                    )
                    .into(),
                });
            }
        });
        Ok(Self {
            child,
            supervisor,
            events,
            _snapshot: snapshot,
        })
    }

    /// Publish an application-side failure before reaping the worker.
    pub fn fail(&self) {
        let _ = self.supervisor.events.try_send(("failed", false));
    }

    /// Write one newline-delimited JSON command and flush it to the worker.
    pub fn send(&mut self, command: &WorkerCommand) -> Result<()> {
        let input = self.child.stdin.as_mut().context(crate::tr!(
            "The audio process is unavailable",
            "O processo de áudio não está disponível"
        ))?;
        serde_json::to_writer(&mut *input, command)?;
        input.write_all(b"\n")?;
        input.flush()?;
        Ok(())
    }
}

impl Drop for Worker {
    /// Request shutdown and reap the child when the terminal leaves the session.
    fn drop(&mut self) {
        let _ = self.send(&WorkerCommand::Shutdown);
        let deadline = Instant::now() + Duration::from_secs(9);
        while Instant::now() < deadline {
            if let Ok(Some(status)) = self.child.try_wait() {
                self.supervisor.close(status.success());
                return;
            }
            thread::sleep(Duration::from_millis(20));
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
        self.supervisor.close(false);
    }
}

/// Run the worker in device-listing mode and return its exit result.
pub fn list_devices(args: &Args) -> Result<()> {
    let (_snapshot, mut command) = launcher::prepare(args)?;
    let status = command
        .arg("--list-devices")
        .status()
        .context("Could not start Python. Run scripts/setup.sh or set --python.")?;
    if !status.success() {
        bail!(
            "{}",
            crate::tr!(
                "Could not list audio devices",
                "Não foi possível listar os microfones"
            )
        );
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Given a terminal decoding worker messages,
    /// When the shared command and event fixtures are loaded,
    /// Then the Rust wire types agree with the worker contract.
    ///
    /// Source: contracts/terminal-worker.json
    #[test]
    fn both_ends_share_the_wire_fixtures() {
        let data: serde_json::Value =
            serde_json::from_str(include_str!("../../../contracts/terminal-worker.json")).unwrap();
        for expected in data["valid_commands"].as_array().unwrap() {
            let command: WorkerCommand = serde_json::from_value(expected.clone()).unwrap();
            assert_eq!(serde_json::to_value(command).unwrap(), *expected);
        }
        for invalid in data["invalid_commands"].as_array().unwrap() {
            assert!(serde_json::from_value::<WorkerCommand>(invalid.clone()).is_err());
        }
        for group in ["wake_events", "diagnostic_events", "reply_events"] {
            for event in data[group].as_array().unwrap() {
                serde_json::from_value::<WorkerEvent>(event.clone()).unwrap();
            }
        }
        let timed = serde_json::from_value::<WorkerEvent>(data["reply_events"][0].clone()).unwrap();
        assert!(matches!(
            timed,
            WorkerEvent::VoiceLevel {
                reply_timing: Some(ReplyTiming {
                    played_ms: 1800,
                    duration_ms: Some(6300)
                }),
                ..
            }
        ));
        for (key, message) in [("version", "supports up to 6"), ("lock", "Another process")] {
            let reply = data["storage_failures"][key].to_string();
            let error = supervision::apply_startup_reply(reply.as_bytes()).unwrap_err();
            assert!(error.to_string().contains(message));
        }
    }

    /// Given a terminal decoding worker messages,
    /// When playback levels and microphone frames arrive,
    /// Then they decode into distinct events.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/backend_client/mod.rs#L170
    #[test]
    fn playback_levels_decode_separately_from_microphone_frames() {
        let event = serde_json::from_str::<WorkerEvent>(
            r#"{"event":"voice_level","id":7,"level_db":-18.5,"playing":true}"#,
        )
        .unwrap();
        assert!(
            matches!(event, WorkerEvent::VoiceLevel { id: 7, level_db, playing: true, .. } if level_db == -18.5)
        );
    }

    /// Given a terminal decoding worker messages,
    /// When conversation context changes without a turn ID,
    /// Then the update decodes as global state.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/backend_client/mod.rs#L181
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

    /// Given a terminal decoding worker messages,
    /// When speaker identity includes optional information,
    /// Then the ID and supplied fields survive decoding.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/backend_client/mod.rs#L196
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
