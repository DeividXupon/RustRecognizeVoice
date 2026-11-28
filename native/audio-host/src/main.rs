//! Select the Windows audio host or portable offline DSP fixture at process startup.

mod dsp;
mod fixture;
#[cfg_attr(not(windows), allow(dead_code))]
mod protocol;
#[cfg(windows)]
mod windows_audio;
/// Dispatch command-line mode and return host startup or fixture failures to the caller.
fn main() {
    if std::env::args().nth(1).as_deref() == Some("--aec-fixture") {
        if let Err(error) = fixture::run() {
            eprintln!("AEC fixture: {error:#}");
            std::process::exit(1);
        }
        return;
    }
    #[cfg(windows)]
    if let Err(error) = windows_audio::run() {
        eprintln!("Audio host: {error:#}");
        std::process::exit(1);
    }
    #[cfg(not(windows))]
    eprintln!("This audio host runs on Windows; Linux supports DSP/unit tests only.");
}
