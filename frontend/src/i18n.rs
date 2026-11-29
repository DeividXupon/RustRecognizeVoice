//! Resolve UI and speech languages independently from installation-local settings.

use anyhow::{Context, Result, bail};
use serde::Deserialize;
use std::{env, fs, path::Path, sync::RwLock};

/// Language preferences read from the household configuration.
#[derive(Deserialize, Default)]
struct Regional {
    ui_language: Option<String>,
    speech_language: Option<String>,
}

/// Resolved display and speech languages for this process.
struct Languages {
    portuguese: bool,
    speech: String,
}

static LANGUAGES: RwLock<Option<Languages>> = RwLock::new(None);

/// Load language overrides and legacy settings before rendering or starting the worker.
pub(crate) fn initialize(root: Option<&Path>) -> Result<()> {
    let mut file = Regional::default();
    let mut dotenv = Default::default();
    if let Some(root) = root {
        dotenv = crate::settings_env::load_settings_env(root)?;
        let directory = env::var("XUPON_CONFIG_DIR")
            .ok()
            .or_else(|| dotenv.get("XUPON_CONFIG_DIR").cloned())
            .filter(|value| !value.trim().is_empty())
            .unwrap_or_else(|| "config".into());
        let path = root.join(directory).join("regional.json");
        if !root.join("data/xupon.sqlite3").is_file() {
            match fs::read(&path) {
                Ok(data) => {
                    file = serde_json::from_slice(&data)
                        .with_context(|| format!("Invalid {}", path.display()))?
                }
                Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                    /// Legacy speech-language setting used when migrating an existing installation.
                    #[derive(Deserialize)]
                    struct OldVoice {
                        language_code: Option<String>,
                    }
                    let old = path.with_file_name("tts.json");
                    if fs::read(old)
                        .ok()
                        .and_then(|bytes| serde_json::from_slice::<OldVoice>(&bytes).ok())
                        .and_then(|voice| voice.language_code)
                        .is_some_and(|language| {
                            matches!(language.to_ascii_lowercase().as_str(), "pt" | "pt-br")
                        })
                    {
                        file.ui_language = Some("pt-BR".into());
                        file.speech_language = Some("pt-BR".into());
                    }
                }
                Err(error) => return Err(error.into()),
            }
        }
    }
    let setting = |key: &str, local: Option<String>, default: &str| {
        env::var(key)
            .ok()
            .filter(|v| !v.trim().is_empty())
            .or_else(|| dotenv.get(key).filter(|v| !v.trim().is_empty()).cloned())
            .or(local)
            .unwrap_or_else(|| default.to_owned())
            .trim()
            .to_owned()
    };
    let ui = setting("XUPON_UI_LANGUAGE", file.ui_language, "en");
    let speech = setting("XUPON_SPEECH_LANGUAGE", file.speech_language, "en-US");
    set_languages(&ui, speech)
}

/// Apply the regional profile resolved by the installation supervisor.
pub(crate) fn set_languages(ui: &str, speech: String) -> Result<()> {
    let ui = ui.replace('_', "-").to_ascii_lowercase();
    let portuguese = match ui.as_str() {
        "pt" | "pt-br" => true,
        "en" | "en-us" | "en-gb" => false,
        _ => bail!("Unsupported UI language {ui:?}. Use en or pt-BR."),
    };
    *LANGUAGES.write().unwrap() = Some(Languages { portuguese, speech });
    Ok(())
}

#[cfg(test)]
thread_local! {
    static TEST_PORTUGUESE: std::cell::Cell<bool> = const { std::cell::Cell::new(false) };
}

/// Set the test thread's language for existing Portuguese UI fixtures.
#[cfg(test)]
pub(crate) fn use_portuguese_for_test() {
    TEST_PORTUGUESE.set(true);
}

/// Check the effective display language for terminal labels.
pub(crate) fn portuguese() -> bool {
    #[cfg(test)]
    if TEST_PORTUGUESE.get() {
        return true;
    }
    LANGUAGES
        .read()
        .unwrap()
        .as_ref()
        .is_some_and(|language| language.portuguese)
}

/// Return the effective language used for spoken prompts.
pub(crate) fn speech_language() -> String {
    LANGUAGES
        .read()
        .unwrap()
        .as_ref()
        .map_or_else(|| "en-US".into(), |language| language.speech.clone())
}

/// Choose the display string using the configured interface language.
#[macro_export]
macro_rules! tr {
    ($english:expr, $portuguese:expr) => {
        if $crate::i18n::portuguese() {
            $portuguese
        } else {
            $english
        }
    };
}

/// Format the selected language template with the caller's arguments.
#[macro_export]
macro_rules! trf {
    ($english:literal, $portuguese:literal $(, $args:expr)* $(,)?) => {
        if $crate::i18n::portuguese() {
            format!($portuguese $(, $args)*)
        } else {
            format!($english $(, $args)*)
        }
    };
}
