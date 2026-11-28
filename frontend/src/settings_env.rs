//! Read installation-local environment settings for the launcher and its children.

use anyhow::{Context, Result, ensure};
use std::{collections::BTreeMap, env, fs, io, path::Path};

/// Read the local settings file and preserve higher-priority process environment values.
pub fn load_settings_env(root: &Path) -> Result<BTreeMap<String, String>> {
    let path = root.join(".env");
    let content = match fs::read_to_string(&path) {
        Ok(content) => content,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(BTreeMap::new()),
        Err(error) => return Err(error).with_context(|| format!("Cannot read {}", path.display())),
    };
    parse_settings(&content)
}

/// Parse supported environment assignments and report malformed lines.
fn parse_settings(content: &str) -> Result<BTreeMap<String, String>> {
    let mut settings = BTreeMap::new();
    for (index, line) in content.lines().enumerate() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let number = index + 1;
        let (key, value) = line
            .split_once('=')
            .with_context(|| format!("Expected KEY=value on .env line {number}"))?;
        let key = key.trim();
        ensure!(
            !key.is_empty()
                && !key.as_bytes()[0].is_ascii_digit()
                && key.bytes().all(|c| c == b'_' || c.is_ascii_alphanumeric()),
            "Invalid variable name on .env line {number}"
        );
        let value = value.trim();
        let parsed = if let Some(delimiter @ ('\'' | '"')) = value.chars().next() {
            value[1..]
                .strip_suffix(delimiter)
                .with_context(|| format!("Unclosed quote on .env line {number}"))?
        } else {
            value
        };
        if env::var_os(key).is_none() && !parsed.is_empty() {
            settings.insert(key.to_owned(), parsed.to_owned());
        }
    }
    Ok(settings)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Given a household environment settings file,
    /// When values contain shell syntax or an entry is invalid,
    /// Then values stay literal and diagnostics exclude secrets.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/settings_env.rs#L56
    #[test]
    fn values_are_literal_and_secrets_are_excluded_from_errors() {
        let entries =
            parse_settings("# example\nXUPON_TEST_LITERAL='$(date) # literal'\nXUPON_TEST_EMPTY=")
                .unwrap();
        assert_eq!(entries["XUPON_TEST_LITERAL"], "$(date) # literal");
        assert!(!entries.contains_key("XUPON_TEST_EMPTY"));
        let error = parse_settings("XUPON_TEST_LITERAL='sensitive").unwrap_err();
        assert!(!error.to_string().contains("sensitive"));
    }
}
