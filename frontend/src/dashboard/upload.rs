//! Stage a bounded model upload before passing its local file to the Python administrator.

use std::{
    fs::{self, OpenOptions},
    io::{self, Read},
    path::{Path, PathBuf},
};
use tiny_http::Request;

// The dashboard accepts matching standalone ONNX files up to 8 MiB.
const MAX_BYTES: usize = 8 * 1024 * 1024;

/// Remove a staging file after validation, including on interrupted uploads or admin failure.
pub(super) struct Upload(PathBuf);

impl Upload {
    /// Stream the browser's binary body to a private file outside the HTTP and JSON buffers.
    pub(super) fn receive(request: &mut Request) -> Result<Self, (u16, &'static str)> {
        let binary = request.headers().iter().any(|header| {
            header.field.equiv("Content-Type")
                && header.value.as_str().split(';').next() == Some("application/octet-stream")
        });
        if !binary {
            return Err((400, "wake_invalid_model"));
        }
        if request.body_length().is_some_and(|len| len > MAX_BYTES) {
            return Err((413, "wake_model_too_large"));
        }
        let path = std::env::temp_dir().join(format!(
            "xupon-wake-{}-{:016x}.upload",
            std::process::id(),
            fastrand::u64(..)
        ));
        let mut options = OpenOptions::new();
        options.write(true).create_new(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        let mut file = options
            .open(&path)
            .map_err(|_| (503, "storage_unavailable"))?;
        let upload = Self(path);
        let bytes = io::copy(
            &mut request.as_reader().take(MAX_BYTES as u64 + 1),
            &mut file,
        );
        drop(file);
        let bytes = bytes.map_err(|_| (400, "wake_invalid_model"))?;
        if bytes > MAX_BYTES as u64 {
            return Err((413, "wake_model_too_large"));
        }
        if bytes == 0 || request.body_length().is_some_and(|len| len as u64 != bytes) {
            return Err((400, "wake_invalid_model"));
        }
        Ok(upload)
    }

    /// Return the staging path for the private admin request.
    pub(super) fn path(&self) -> &Path {
        &self.0
    }
}

impl Drop for Upload {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}
