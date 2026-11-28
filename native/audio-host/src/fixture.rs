//! Offline harness: exact production DSP, no devices, services or credentials.
use crate::dsp::EchoProcessor;
use anyhow::{Result, ensure};
use std::{fs, io::Write};

/// Exercise production echo processing on fixture samples and report the resulting measurements.
pub fn run() -> Result<()> {
    let args: Vec<_> = std::env::args().collect();
    ensure!(
        args.len() == 6,
        "--aec-fixture far.pcm mic.pcm cleaned.pcm delay_ms (PCM s16le/16k/mono)"
    );
    let far = fs::read(&args[2])?;
    let mic = fs::read(&args[3])?;
    ensure!(
        far.len() == mic.len() && far.len().is_multiple_of(2) && far.len() <= 16_000_000,
        "Fixture inputs must have the same even byte length, up to 16 MB"
    );
    let delay: i32 = args[5].parse()?;
    ensure!(
        (0..=500).contains(&delay),
        "Delay must be between 0 and 500 ms"
    );
    let mut aec = EchoProcessor::new(16000, 16000);
    let mut output = fs::File::create(&args[4])?;
    for (reference, capture) in far.chunks(320).zip(mic.chunks(320)) {
        let decode = |data: &[u8]| {
            let mut frame = [0.0f32; 160];
            for (out, sample) in frame.iter_mut().zip(data.as_chunks::<2>().0.iter()) {
                *out = i16::from_le_bytes(*sample) as f32 / 32768.0;
            }
            frame
        };
        aec.render(&decode(reference))?;
        let frame = aec.capture(&decode(capture), delay)?;
        for sample in frame.iter().take(capture.len() / 2) {
            output.write_all(&sample.to_le_bytes())?;
        }
    }
    output.flush()?;
    println!(
        "{{\"frames\":{},\"sample_rate\":16000,\"processor\":\"sonora-aec3-0.3.0\"}}",
        mic.len() / 2
    );
    Ok(())
}
