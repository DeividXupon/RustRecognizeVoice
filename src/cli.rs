use clap::Parser;
use std::path::PathBuf;

#[derive(Debug, Parser)]
#[command(
    version,
    about = "Detecta a palavra de ativação ou coleta amostras de voz com --collect"
)]
pub struct Args {
    /// Modelo openWakeWord ONNX treinado para a palavra desejada
    #[arg(long, default_value = "models/xupon.onnx")]
    pub model: PathBuf,
    /// Nome exibido na tela; não altera o que o modelo reconhece
    #[arg(long, default_value = "Xupon esculta")]
    pub word: String,
    /// Limiar do score (0 < valor <= 1); menor = mais sensível
    #[arg(long, default_value = "0.8", value_parser = threshold)]
    pub threshold: f32,
    /// Blocos consecutivos com score >= limiar para confirmar (cada bloco tem 80 ms)
    #[arg(long, default_value = "3", value_parser = clap::value_parser!(u8).range(1..=25))]
    pub confirm_frames: u8,
    /// Intervalo mínimo entre ativações, em milissegundos
    #[arg(long, default_value = "2000")]
    pub cooldown_ms: u64,
    /// Mantém apenas a palavra de ativação local, sem transcrição na nuvem
    #[arg(long)]
    pub no_transcription: bool,
    /// Transcreve sem enviar o texto ao Gemini para gerar uma resposta
    #[arg(long)]
    pub no_answer: bool,
    /// Mostra a resposta em texto sem sintetizar nem reproduzir a voz
    #[arg(long)]
    pub no_voice: bool,
    /// Projeto do Google Cloud para o Gemini; por padrão lê config/cloud.json
    #[arg(long)]
    pub cloud_project: Option<String>,
    /// Índice do microfone; por padrão usa a entrada padrão do sistema ao iniciar
    #[arg(long)]
    pub device: Option<u32>,
    /// Mostra os dispositivos padrão; no modo legacy, lista as entradas disponíveis
    #[arg(long, conflicts_with = "demo")]
    pub list_devices: bool,
    /// Interpretador com as dependências instaladas; procura .venv automaticamente
    #[arg(long)]
    pub python: Option<PathBuf>,
    /// Testa apenas a interface; espaço simula uma ativação, sem abrir microfone
    #[arg(long)]
    pub demo: bool,
    /// Coleta amostras WAV para treinamento, sem precisar de modelo
    #[arg(long, conflicts_with_all = ["demo", "list_devices"])]
    pub collect: bool,
    /// Pasta persistente das gravações de treinamento
    #[arg(long, default_value = "data/xupon")]
    pub samples_dir: PathBuf,
    /// Mantém áudio sem filtro (comportamento padrão)
    #[arg(long)]
    pub raw_audio: bool,
    /// Ativa o filtro opcional de ruído; pode alterar o timbre da voz
    #[arg(long, conflicts_with = "raw_audio")]
    pub denoise: bool,
    /// Saída de áudio: auto usa Windows no WSL; pulse usa o servidor Linux
    #[arg(long, default_value = "auto", value_parser = ["auto", "windows", "pulse"])]
    pub playback_backend: String,
    /// Pipeline contínuo ou fluxo anterior para comparação e diagnóstico
    #[arg(long, default_value = "streaming", value_parser = ["streaming", "legacy"])]
    pub pipeline: String,
}

fn threshold(text: &str) -> Result<f32, String> {
    let value = text
        .parse::<f32>()
        .map_err(|_| "Use um número entre 0 e 1")?;
    if value.is_finite() && value > 0.0 && value <= 1.0 {
        Ok(value)
    } else {
        Err("O limiar deve ser maior que 0 e no máximo 1".into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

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
