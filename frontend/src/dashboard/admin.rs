//! Keep settings and vendor authentication in the embedded Python installation.
use crate::{
    cli::Args,
    worker::{Snapshot, python_command},
};
use anyhow::{Context, Result};
use serde_json::Value;
use std::{
    io::{BufRead, BufReader, Write},
    process::{Child, ChildStdout, Stdio},
};

/// Serialized JSON-lines connection independent of the voice process.
pub(super) struct Admin {
    child: Child,
    output: BufReader<ChildStdout>,
    _snapshot: Snapshot,
}

impl Admin {
    /// Launch with the same configuration precedence and interpreter as the voice worker.
    pub(super) fn start(args: &Args) -> Result<Self> {
        let (snapshot, mut command) = python_command(args)?;
        if let Some(project) = &args.cloud_project {
            command.env("XUPON_DASHBOARD_PROJECT", project);
        }
        command.env(
            "XUPON_DASHBOARD_WAKE_LOCKED",
            if args.explicit_model { "1" } else { "0" },
        );
        let mut child = command
            .args(["-u", "-m", "xupon.bootstrap.dashboard"])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()?;
        let output = BufReader::new(
            child
                .stdout
                .take()
                .context("Dashboard output unavailable")?,
        );
        Ok(Self {
            child,
            output,
            _snapshot: snapshot,
        })
    }

    /// Exchange one bounded browser operation without passing secrets in arguments or logs.
    pub(super) fn call(&mut self, route: &str, body: Value) -> Result<Value> {
        let input = self.child.stdin.as_mut().context("Dashboard closed")?;
        serde_json::to_writer(&mut *input, &(route, body))?;
        input.write_all(b"\n")?;
        input.flush()?;
        let mut line = String::new();
        self.output.read_line(&mut line)?;
        Ok(serde_json::from_str(&line)?)
    }
}

impl Drop for Admin {
    fn drop(&mut self) {
        drop(self.child.stdin.take());
        let _ = self.child.wait();
    }
}
