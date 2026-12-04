//! Parse terminal startup options and resolve user-supplied paths at invocation time.

use clap::{ArgMatches, FromArgMatches, Parser, parser::ValueSource};
use std::path::{Path, PathBuf};

/// Terminal launch options shared by interactive and device-listing modes.
#[derive(Debug, Clone, Parser)]
#[command(
    version,
    about = crate::tr!("Chat with Xupon in the terminal", "Converse com o Xupon no terminal")
)]
pub struct Args {
    /// openWakeWord ONNX classifier trained for the requested wake word
    #[arg(help = crate::tr!("openWakeWord ONNX classifier trained for the requested wake word", "Modelo openWakeWord ONNX treinado para a palavra desejada"), long, default_value = "models/xupon.onnx")]
    pub model: PathBuf,
    /// The invocation explicitly overrides the installed wake model.
    #[arg(skip)]
    pub explicit_model: bool,
    /// Display name for the wake word. The classifier determines which word is recognized
    #[arg(help = crate::tr!("Display name for the wake word. The classifier determines which word is recognized", "Nome exibido na tela; não altera o que o modelo reconhece"), long, default_value = "Xupon")]
    pub word: String,
    /// The invocation explicitly overrides the worker's wake-word label.
    #[arg(skip)]
    pub explicit_word: bool,
    /// Minimum confidence score in (0, 1]. Lower values increase sensitivity
    #[arg(help = crate::tr!("Minimum confidence score in (0, 1]. Lower values increase sensitivity", "Limiar do score (0 < valor <= 1); menor = mais sensível"), long, default_value = "0.75", value_parser = threshold)]
    pub threshold: f64,
    /// The invocation explicitly overrides the selected model's threshold.
    #[arg(skip)]
    pub explicit_threshold: bool,
    /// Consecutive 80 ms frames at or above the threshold needed for activation
    #[arg(help = crate::tr!("Consecutive 80 ms frames at or above the threshold needed for activation", "Blocos consecutivos com score >= limiar para confirmar (cada bloco tem 80 ms)"), long, default_value = "1", value_parser = clap::value_parser!(u8).range(1..=25))]
    pub confirm_frames: u8,
    /// Minimum time between activations, in milliseconds
    #[arg(help = crate::tr!("Minimum time between activations, in milliseconds", "Intervalo mínimo entre ativações, em milissegundos"), long, default_value = "2000")]
    pub cooldown_ms: u64,
    /// Run local wake-word detection with cloud transcription disabled
    #[arg(help = crate::tr!("Run local wake-word detection with cloud transcription disabled", "Mantém apenas a palavra de ativação local, sem transcrição na nuvem"), long)]
    pub no_transcription: bool,
    /// Transcribe speech with reply generation disabled
    #[arg(help = crate::tr!("Transcribe speech with reply generation disabled", "Transcreve a fala sem gerar uma resposta"), long)]
    pub no_answer: bool,
    /// Display replies as text with speech synthesis disabled
    #[arg(help = crate::tr!("Display replies as text with speech synthesis disabled", "Mostra a resposta em texto sem sintetizar nem reproduzir a voz"), long)]
    pub no_voice: bool,
    /// Open the conversation dashboard with the system's audio devices.
    #[arg(help = crate::tr!("Open the conversation dashboard with audio enabled", "Abre o painel de conversa com áudio ativado"), long)]
    pub audio: bool,
    /// Chat by keyboard without opening audio devices
    #[arg(skip)]
    pub text_only: bool,
    /// Google Cloud project for Gemini. Defaults to the installation setting
    #[arg(help = crate::tr!("Google Cloud project for Gemini. Defaults to the installation setting", "Projeto do Google Cloud para o Gemini, com padrão da instalação"), long)]
    pub cloud_project: Option<String>,
    /// Microphone index. Defaults to the system input
    #[arg(help = crate::tr!("Microphone index. Defaults to the system input", "Índice do microfone; por padrão usa a entrada padrão do sistema ao iniciar"), long)]
    pub device: Option<u32>,
    /// List system audio devices and identify the default microphone
    #[arg(help = crate::tr!("List audio devices and the default input", "Lista os dispositivos de áudio e a entrada padrão"), long, conflicts_with = "demo")]
    pub list_devices: bool,
    /// Python interpreter with dependencies installed. Uses the local .venv when available
    #[arg(help = crate::tr!("Python interpreter with dependencies installed. Uses the local .venv when available", "Interpretador com as dependências instaladas; procura .venv automaticamente"), long)]
    pub python: Option<PathBuf>,
    /// Preview the interface. Space simulates an activation while the microphone stays closed
    #[arg(help = crate::tr!("Preview the interface. Space simulates an activation while the microphone stays closed", "Testa apenas a interface; espaço simula uma ativação, sem abrir microfone"), long)]
    pub demo: bool,
    /// Display animated eyes. Combine with --demo for an offline preview
    #[arg(help = crate::tr!("Display animated eyes. Combine with --demo for an offline preview", "Usa a tela dos olhos no assistente; com --demo, sorteia expressões sem microfone"), long, conflicts_with = "list_devices")]
    pub eyes: bool,
    /// Capture raw audio (default)
    #[arg(help = crate::tr!("Capture raw audio (default)", "Mantém áudio sem filtro (comportamento padrão)"), long)]
    pub raw_audio: bool,
    /// Apply optional noise reduction, which can affect voice timbre
    #[arg(help = crate::tr!("Apply optional noise reduction, which can affect voice timbre", "Ativa o filtro opcional de ruído; pode alterar o timbre da voz"), long, conflicts_with = "raw_audio")]
    pub denoise: bool,
    /// Playback backend. Auto selects an available system output
    #[arg(help = crate::tr!("Playback backend. Auto selects the default audio output", "Saída de áudio: auto usa a saída padrão do sistema"), long, default_value = "auto", value_parser = ["auto", "windows", "pulse"])]
    pub playback_backend: String,
    /// Enable voice and select its audio pipeline
    #[arg(help = crate::tr!("Audio pipeline. Auto selects the installed Windows host or system audio", "Pipeline de áudio. Auto seleciona o host Windows instalado ou o áudio do sistema"), long, default_value = "auto", value_parser = ["auto", "streaming", "legacy"])]
    pub pipeline: String,
}

impl Args {
    /// Resolve explicitly supplied paths against the caller's directory before changing the working directory.
    pub fn at_invocation(matches: &ArgMatches, directory: &Path) -> Result<Self, clap::Error> {
        let mut args = Self::from_arg_matches(matches)?;
        let audio_options = [
            "model",
            "word",
            "threshold",
            "confirm_frames",
            "cooldown_ms",
            "no_transcription",
            "no_answer",
            "no_voice",
            "device",
            "list_devices",
            "eyes",
            "raw_audio",
            "denoise",
            "playback_backend",
            "pipeline",
        ];
        args.text_only = !args.audio
            && !args.demo
            && !audio_options
                .into_iter()
                .any(|id| matches.value_source(id) == Some(ValueSource::CommandLine));
        // The worker changes directory to the installation. Only built-in defaults
        // are installation-relative. Paths explicitly supplied belong to the caller.
        args.explicit_model = matches.value_source("model") == Some(ValueSource::CommandLine);
        args.explicit_word = matches.value_source("word") == Some(ValueSource::CommandLine);
        args.explicit_threshold =
            matches.value_source("threshold") == Some(ValueSource::CommandLine);
        if args.explicit_model {
            args.model = directory.join(args.model);
        }
        Ok(args)
    }
}

/// Parse a finite wake probability in the accepted range or report a command-line error.
fn threshold(text: &str) -> Result<f64, String> {
    let value = text.parse::<f64>().map_err(|_| {
        crate::tr!(
            "Enter a number between 0 and 1",
            "Use um número entre 0 e 1"
        )
    })?;
    if value.is_finite() && value > 0.0 && value <= 1.0 {
        Ok(value)
    } else {
        Err(crate::tr!(
            "Threshold must be greater than 0 and at most 1",
            "O limiar deve ser maior que 0 e no máximo 1"
        )
        .into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use clap::CommandFactory;

    /// Given a terminal invocation,
    /// When the caller supplies relative paths,
    /// Then resolution uses the caller's directory.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/cli.rs#L117
    #[test]
    fn explicit_paths_remain_relative_to_the_callers_directory() {
        let invocation = Path::new("/different/checkout");
        let matches = Args::command()
            .try_get_matches_from(["xupon", "--model", "my/model.onnx"])
            .unwrap();
        let args = Args::at_invocation(&matches, invocation).unwrap();
        assert_eq!(args.model, invocation.join("my/model.onnx"));
        assert!(!args.text_only);
        let defaults = Args::command().try_get_matches_from(["xupon"]).unwrap();
        let args = Args::at_invocation(&defaults, invocation).unwrap();
        assert_eq!(args.model, Path::new("models/xupon.onnx"));
        assert!(args.text_only);
    }

    /// Given a development dashboard launch,
    /// When audio is enabled without selecting a pipeline or view,
    /// Then the dashboard uses automatic system audio and does not start in the eyes view.
    /// Source: docs/reference/controls.md#choose-a-run-mode
    #[test]
    fn audio_opens_the_dashboard_with_automatic_audio() {
        let matches = Args::command()
            .try_get_matches_from(["xupon", "--audio"])
            .unwrap();
        let args = Args::at_invocation(&matches, Path::new("/checkout")).unwrap();
        assert!(!args.text_only);
        assert!(!args.eyes);
        assert_eq!(args.pipeline, "auto");
    }

    /// Given a terminal invocation,
    /// When no calibration flags are supplied,
    /// Then Xupon starts at a 0.75 threshold with one frame and a two-second cooldown.
    ///
    /// Source: docs/wake-word.md
    #[test]
    fn defaults_use_the_xupon_wake_model() {
        let args = Args::try_parse_from(["xupon"]).unwrap();
        assert_eq!(args.word, "Xupon");
        assert_eq!(args.threshold, 0.75);
        assert_eq!(args.confirm_frames, 1);
        assert_eq!(args.cooldown_ms, 2000);
    }

    /// Given a terminal invocation,
    /// When confirmation or filter settings are overridden,
    /// Then valid confirmation counts are accepted and invalid filters rejected.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/cli.rs#L145
    #[test]
    fn accepts_confirmation_override_and_rejects_invalid_filters() {
        let args =
            Args::try_parse_from(["xupon", "--threshold", "0.9", "--confirm-frames", "4"]).unwrap();
        assert_eq!(args.threshold, 0.9);
        assert_eq!(args.confirm_frames, 4);
        for invalid in ["0", "26", "-1", "3.5"] {
            assert!(Args::try_parse_from(["xupon", "--confirm-frames", invalid]).is_err());
        }
        for invalid in ["0", "1.1", "NaN", "inf"] {
            assert!(Args::try_parse_from(["xupon", "--threshold", invalid]).is_err());
        }
    }
}
