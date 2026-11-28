//! Coordinate capture and far-end render samples for the local echo canceller.

use anyhow::{Result, anyhow};
use sonora::{AudioProcessing, Config, StreamConfig, config::EchoCanceller};

/// Own the pinned AEC3 state shared by capture and far-end reference blocks.
pub struct EchoProcessor {
    apm: AudioProcessing,
    capture: StreamConfig,
    render: StreamConfig,
}
impl EchoProcessor {
    /// Initialize echo processing for the host block format.
    pub fn new(capture_rate: u32, render_rate: u32) -> Self {
        let capture = StreamConfig::new(capture_rate, 1);
        let render = StreamConfig::new(render_rate, 1);
        let apm = AudioProcessing::builder()
            .config(Config {
                echo_canceller: Some(EchoCanceller::default()),
                ..Config::default()
            })
            .capture_config(capture)
            .render_config(render)
            .echo_detector(true)
            .build();
        Self {
            apm,
            capture,
            render,
        }
    }
    /// Feed the far-end playback reference into the echo canceller.
    pub fn render(&mut self, audio: &[f32]) -> Result<()> {
        let mut sink = vec![0.0; audio.len()];
        self.apm
            .process_render_f32_with_config(&[audio], &self.render, &self.render, &mut [&mut sink])
            .map_err(|e| anyhow!("AEC render: {e:?}"))
    }
    /// Return 10 ms of mono 16 kHz PCM16 after cancelling the playback reference.
    ///
    /// `audio` is one capture block at the configured input rate. `delay_ms` measures
    /// the age of the render reference and is clamped to AEC3's 0–500 ms range.
    ///
    /// # Errors
    ///
    /// The audio processor rejected the delay or could not process the capture block.
    pub fn capture(&mut self, audio: &[f32], delay_ms: i32) -> Result<[i16; 160]> {
        self.apm
            .set_stream_delay_ms(delay_ms.clamp(0, 500))
            .map_err(|e| anyhow!("AEC delay: {e:?}"))?;
        let mut cleaned = [0.0; 160];
        self.apm
            .process_capture_f32_with_config(
                &[audio],
                &self.capture,
                &StreamConfig::new(16000, 1),
                &mut [&mut cleaned],
            )
            .map_err(|e| anyhow!("AEC capture: {e:?}"))?;
        Ok(cleaned.map(|v| (v.clamp(-1.0, 1.0) * 32767.0).round() as i16))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    /// Given synthetic speaker reference and capture PCM,
    /// When the capture contains delayed echo and independent near-end speech,
    /// Then echo is attenuated while near-end speech survives.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/native/audio-host/src/dsp.rs#L68
    #[test]
    fn cancels_delayed_echo_and_preserves_independent_near_end_speech() {
        let mut aec = EchoProcessor::new(16000, 16000);
        let mut history = std::collections::VecDeque::from(vec![[0.0f32; 160]; 5]);
        let mut seed = 5u32;
        let (mut input_power, mut echo_power, mut near_power) = (0.0f64, 0.0f64, 0.0f64);
        for frame in 0..2400 {
            let mut far = [0.0; 160];
            for (i, v) in far.iter_mut().enumerate() {
                seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
                let t = (frame * 160 + i) as f32 / 16000.0;
                *v = (((seed >> 8) as f32 / 16777216.0) - 0.5) * 0.6
                    + (t * 220.0 * std::f32::consts::TAU).sin() * 0.02;
            }
            let delayed = history.pop_front().unwrap();
            history.push_back(far);
            let mut capture = delayed.map(|v| v * 0.55);
            if frame >= 2000 {
                for (i, v) in capture.iter_mut().enumerate() {
                    let t = (frame * 160 + i) as f32 / 16000.0;
                    *v += (t * 733.0 * std::f32::consts::TAU).sin() * 0.14;
                }
            }
            aec.render(&far).unwrap();
            let output = aec.capture(&capture, 50).unwrap();
            if (1600..2000).contains(&frame) {
                input_power += capture.iter().map(|v| (*v as f64).powi(2)).sum::<f64>();
                echo_power += output
                    .iter()
                    .map(|v| (*v as f64 / 32768.0).powi(2))
                    .sum::<f64>();
            }
            if frame >= 2200 {
                near_power += output
                    .iter()
                    .map(|v| (*v as f64 / 32768.0).powi(2))
                    .sum::<f64>();
            }
        }
        let erle = 10.0 * (input_power / echo_power.max(1e-12)).log10();
        eprintln!(
            "Synthetic AEC3 ERLE={erle:.1}dB near_rms={:.4}",
            (near_power / 32000.0).sqrt()
        );
        assert!(erle > 10.0, "echo reduction {erle:.2}dB");
        assert!(
            (near_power / 32000.0).sqrt() > 0.035,
            "double talk was suppressed"
        );
    }

    /// Given synthetic speaker reference and capture PCM,
    /// When 48 kHz capture and reference are resampled,
    /// Then both produce aligned 16 kHz data.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/native/audio-host/src/dsp.rs#L119
    #[test]
    fn native_48khz_capture_and_reference_resample_to_16khz() {
        let mut aec = EchoProcessor::new(48000, 48000);
        let mut history = std::collections::VecDeque::from(vec![[0.0f32; 480]; 5]);
        let mut seed = 7u32;
        let mut output_power = 0.0f64;
        for frame in 0..2200 {
            let far = std::array::from_fn::<_, 480, _>(|_| {
                seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
                (((seed >> 8) as f32 / 16777216.0) - 0.5) * 0.6
            });
            let capture = history.pop_front().unwrap().map(|v| v * 0.55);
            history.push_back(far);
            aec.render(&far).unwrap();
            let output = aec.capture(&capture, 50).unwrap();
            assert_eq!(output.len(), 160);
            if frame >= 2000 {
                output_power += output
                    .iter()
                    .map(|v| (*v as f64 / 32768.0).powi(2))
                    .sum::<f64>();
            }
        }
        let rms = (output_power / 32000.0).sqrt();
        assert!(rms < 0.01, "48k echo residual RMS {rms}");
    }
}
