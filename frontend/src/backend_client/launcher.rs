//! Locate a working project or prepare an owned snapshot of the embedded worker.

use crate::cli::Args;
use anyhow::{Context, Result};
use std::{
    env, fs,
    path::PathBuf,
    process::Command,
    time::{SystemTime, UNIX_EPOCH},
};

include!(concat!(env!("OUT_DIR"), "/embedded.rs"));

/// Keep the extracted worker files alive until the child process has exited.
pub struct Snapshot {
    pub root: PathBuf,
    path: PathBuf,
}

impl Snapshot {
    /// Use the private snapshot generation to identify one voice process.
    pub(super) fn run_id(&self) -> String {
        self.path
            .file_name()
            .unwrap()
            .to_string_lossy()
            .into_owned()
    }
}

impl Drop for Snapshot {
    /// Remove the temporary snapshot when its final owner releases it.
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.path);
    }
}

/// Resolve the project directory used for local configuration and worker execution.
pub(crate) fn project_root() -> Result<PathBuf> {
    if let Some(root) = env::var_os("XUPON_ROOT") {
        return PathBuf::from(root)
            .canonicalize()
            .context("Invalid XUPON_ROOT");
    }
    for path in [env::current_dir()?, env::current_exe()?] {
        if let Some(root) = path.ancestors().find(|dir| {
            dir.join("config/pipeline.json").is_file() && dir.join("scripts/setup.sh").is_file()
        }) {
            return Ok(root.to_owned());
        }
    }
    anyhow::bail!("Cannot locate Xupon settings. Set XUPON_ROOT to the installation directory.")
}

/// Prepare the worker entry point and retain any temporary files needed to launch it.
pub(crate) fn python_command(args: &Args) -> Result<(Snapshot, Command)> {
    let root = project_root()?;
    let runtime = root.join(".runtime/worker");
    fs::create_dir_all(&runtime)?;
    let path = runtime.join(format!(
        "{}-{}",
        std::process::id(),
        SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos()
    ));
    fs::create_dir(&path)?;
    let snapshot = Snapshot { root, path };
    for (relative, contents) in EMBEDDED {
        let file = snapshot.path.join(relative);
        fs::create_dir_all(file.parent().unwrap())?;
        fs::write(file, contents)?;
    }
    let command = command_for(args, &snapshot)?;
    Ok((snapshot, command))
}

/// Start another local Python entry point from an already extracted snapshot.
pub(super) fn command_for(args: &Args, snapshot: &Snapshot) -> Result<Command> {
    let local_python = if cfg!(windows) {
        ".venv/Scripts/python.exe"
    } else {
        ".venv/bin/python"
    };
    let python = match &args.python {
        Some(path) if path.components().count() > 1 && !path.is_absolute() => {
            env::current_dir()?.join(path)
        }
        Some(path) => path.clone(),
        None if snapshot.root.join(local_python).is_file() => snapshot.root.join(local_python),
        None => PathBuf::from(if cfg!(windows) { "python" } else { "python3" }),
    };
    let mut command = Command::new(python);
    command
        .current_dir(&snapshot.root)
        .envs(crate::settings_env::load_settings_env(&snapshot.root)?)
        .env("XUPON_ROOT", &snapshot.root)
        .env("XUPON_RESOURCES", &snapshot.path)
        .env("PYTHONPATH", &snapshot.path);
    Ok(command)
}

/// Build the voice process with its effective provider credentials and launch arguments.
pub(super) fn prepare(args: &Args) -> Result<(Snapshot, Command)> {
    let (snapshot, mut command) = python_command(args)?;
    command.args(["-u", "-m", "xupon.bootstrap.worker"]);
    apply_worker_options(args, &mut command);
    Ok((snapshot, command))
}

/// Supply the same options to the worker and the supervisor that records its pipeline.
pub(super) fn apply_worker_options(args: &Args, command: &mut Command) {
    command
        .arg("--playback-backend")
        .arg(&args.playback_backend)
        .arg("--pipeline")
        .arg(&args.pipeline)
        .args(["--confirm-frames", &args.confirm_frames.to_string()])
        .args(["--cooldown-ms", &args.cooldown_ms.to_string()]);
    if args.explicit_model {
        command.arg("--model").arg(&args.model);
    }
    if args.explicit_word {
        command.args(["--word", &args.word]);
    }
    if args.explicit_threshold {
        command.args(["--threshold", &args.threshold.to_string()]);
    }
    if args.no_transcription {
        command.arg("--no-transcription");
    }
    if args.no_answer {
        command.arg("--no-answer");
    }
    if args.no_voice {
        command.arg("--no-voice");
    }
    if args.text_only {
        command.arg("--text-only");
    }
    if let Some(project) = &args.cloud_project {
        command.args(["--cloud-project", project]);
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
}
