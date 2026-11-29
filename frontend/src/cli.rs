//! Parse terminal startup options and resolve user-supplied paths at invocation time.

use clap::{ArgMatches, FromArgMatches, Parser, parser::ValueSource};
use std::path::{Path, PathBuf};

/// Terminal launch options shared by interactive, collection and device-listing modes.
#[derive(Debug, Clone, Parser)]
#[command(
    version,
    about = crate::tr!("Listen for the wake word or collect voice samples with --collect", "Detecta a palavra de ativação ou coleta amostras de voz com --collect")
)]
pub struct Args {
    /// openWakeWord ONNX classifier trained for the requested wake word
    #[arg(help = crate::tr!("openWakeWord ONNX classifier trained for the requested wake word", "Modelo openWakeWord ONNX treinado para a palavra desejada"), long, default_value = "models/xupon.onnx")]
    pub model: PathBuf,
    /// Display name for the wake word. The classifier determines which word is recognized
    #[arg(help = crate::tr!("Display name for the wake word. The classifier determines which word is recognized", "Nome exibido na tela; não altera o que o modelo reconhece"), long, default_value = "Xupon")]
    pub word: String,
    /// Minimum confidence score in (0, 1]. Lower values increase sensitivity
    #[arg(help = crate::tr!("Minimum confidence score in (0, 1]. Lower values increase sensitivity", "Limiar do score (0 < valor <= 1); menor = mais sensível"), long, default_value = "0.999622", value_parser = threshold)]
    pub threshold: f64,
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
    /// Google Cloud project for Gemini. Defaults to config/cloud.json
    #[arg(help = crate::tr!("Google Cloud project for Gemini. Defaults to config/cloud.json", "Projeto do Google Cloud para o Gemini; por padrão lê config/cloud.json"), long)]
    pub cloud_project: Option<String>,
    /// Microphone index. Defaults to the system input
    #[arg(help = crate::tr!("Microphone index. Defaults to the system input", "Índice do microfone; por padrão usa a entrada padrão do sistema ao iniciar"), long)]
    pub device: Option<u32>,
    /// List default devices, or all available inputs in legacy mode
    #[arg(help = crate::tr!("List default devices, or all available inputs in legacy mode", "Mostra os dispositivos padrão; no modo legacy, lista as entradas disponíveis"), long, conflicts_with = "demo")]
    pub list_devices: bool,
    /// Python interpreter with dependencies installed. Uses the local .venv when available
    #[arg(help = crate::tr!("Python interpreter with dependencies installed. Uses the local .venv when available", "Interpretador com as dependências instaladas; procura .venv automaticamente"), long)]
    pub python: Option<PathBuf>,
    /// Preview the interface. Space simulates an activation while the microphone stays closed
    #[arg(help = crate::tr!("Preview the interface. Space simulates an activation while the microphone stays closed", "Testa apenas a interface; espaço simula uma ativação, sem abrir microfone"), long)]
    pub demo: bool,
    /// Display animated eyes. Combine with --demo for an offline preview
    #[arg(help = crate::tr!("Display animated eyes. Combine with --demo for an offline preview", "Usa a tela dos olhos no assistente; com --demo, sorteia expressões sem microfone"), long, conflicts_with_all = ["collect", "list_devices"])]
    pub eyes: bool,
    /// Collect WAV samples for training without loading a wake-word model
    #[arg(help = crate::tr!("Collect WAV samples for training without loading a wake-word model", "Coleta amostras WAV para treinamento, sem precisar de modelo"), long, conflicts_with_all = ["demo", "list_devices"])]
    pub collect: bool,
    /// Directory for saved training recordings
    #[arg(help = crate::tr!("Directory for saved training recordings", "Pasta persistente das gravações de treinamento"), long, default_value = "data/xupon")]
    pub samples_dir: PathBuf,
    /// Capture raw audio (default)
    #[arg(help = crate::tr!("Capture raw audio (default)", "Mantém áudio sem filtro (comportamento padrão)"), long)]
    pub raw_audio: bool,
    /// Apply optional noise reduction, which can affect voice timbre
    #[arg(help = crate::tr!("Apply optional noise reduction, which can affect voice timbre", "Ativa o filtro opcional de ruído; pode alterar o timbre da voz"), long, conflicts_with = "raw_audio")]
    pub denoise: bool,
    /// Playback backend. Auto uses Windows on WSL and Pulse uses the Linux sound server
    #[arg(help = crate::tr!("Playback backend. Auto uses Windows on WSL and Pulse uses the Linux sound server", "Saída de áudio: auto usa Windows no WSL; pulse usa o servidor Linux"), long, default_value = "auto", value_parser = ["auto", "windows", "pulse"])]
    pub playback_backend: String,
    /// Select the streaming or legacy pipeline
    #[arg(help = crate::tr!("Select the streaming or legacy pipeline", "Pipeline contínuo ou fluxo anterior para comparação e diagnóstico"), long, default_value = "streaming", value_parser = ["streaming", "legacy"])]
    pub pipeline: String,
}

impl Args {
    /// Resolve explicitly supplied paths against the caller's directory before changing the working directory.
    pub fn at_invocation(matches: &ArgMatches, directory: &Path) -> Result<Self, clap::Error> {
        let mut args = Self::from_arg_matches(matches)?;
        // The worker changes directory to the installation. Only built-in defaults
        // are installation-relative. Paths explicitly supplied belong to the caller.
        for (name, path) in [
            ("model", &mut args.model),
            ("samples_dir", &mut args.samples_dir),
        ] {
            if matches.value_source(name) == Some(ValueSource::CommandLine) {
                *path = directory.join(&*path);
            }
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

    /// Given a terminal invocation,
    /// When the caller supplies relative paths,
    /// Then resolution uses the caller's directory.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/cli.rs#L117
    #[test]
    fn explicit_paths_remain_relative_to_the_callers_directory() {
        use clap::CommandFactory;
        let invocation = Path::new("/different/checkout");
        let matches = Args::command()
            .try_get_matches_from(["xupon", "--model", "my/model.onnx"])
            .unwrap();
        let args = Args::at_invocation(&matches, invocation).unwrap();
        assert_eq!(args.model, invocation.join("my/model.onnx"));
        assert_eq!(args.samples_dir, Path::new("data/xupon"));

        let matches = Args::command()
            .try_get_matches_from(["xupon", "--collect", "--samples-dir", "recordings"])
            .unwrap();
        let args = Args::at_invocation(&matches, invocation).unwrap();
        assert_eq!(args.samples_dir, invocation.join("recordings"));
        assert_eq!(args.model, Path::new("models/xupon.onnx"));
    }

    /// Given a terminal invocation,
    /// When no calibration flags are supplied,
    /// Then the shipped classifier settings are selected.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/frontend/src/cli.rs#L136
    #[test]
    fn defaults_match_the_colab_classifier() {
        let args = Args::try_parse_from(["xupon"]).unwrap();
        assert_eq!(args.word, "Xupon");
        assert_eq!(args.threshold, 0.999622);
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
