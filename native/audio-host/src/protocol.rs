//! Exchange bounded length-prefixed control, capture, PCM and event packets with the worker.

use anyhow::{Result, ensure};
use crossbeam_channel::{Receiver, Sender};
use serde::Deserialize;
use serde_json::Value;
use std::io::{Read, Write};

/// Maximum number of bytes after the length prefix, including the packet kind.
pub const MAX_PACKET: usize = 65536;
/// A serialized control operation received over the worker pipe.
#[derive(Debug, Deserialize)]
#[serde(tag = "command", rename_all = "snake_case")]
pub enum Command {
    Begin { turn_id: u64 },
    Finish { turn_id: u64 },
    Cancel { turn_id: u64 },
    Shutdown,
}
/// A decoded worker command or tagged PCM payload.
#[derive(Debug)]
pub enum Input {
    Control(Command),
    Pcm(u64, Vec<i16>),
}
/// A host event or captured audio frame ready for the worker pipe.
#[derive(Clone)]
pub struct Output {
    pub events: Sender<Vec<u8>>,
    pub capture: Sender<Vec<u8>>,
}
impl Output {
    /// Wrap a host notification as a wire output item.
    pub fn event(&self, event: Value) {
        let mut data = vec![4];
        data.extend(event.to_string().as_bytes());
        if self.events.try_send(data).is_err() {
            eprintln!("IPC event consumer stalled or disconnected");
            std::process::exit(1);
        }
    }
    /// Queue one mono PCM16 block without blocking the audio thread.
    ///
    /// The generation changes when an endpoint is reopened. The sequence and the QPC
    /// timestamp (100 ns units) let the worker discard stale frames. A full capture
    /// queue returns `false` so the caller can report a discontinuity.
    pub fn capture(&self, generation: u64, sequence: u64, qpc: u64, pcm: &[i16]) -> bool {
        let mut data = vec![3];
        data.extend(generation.to_le_bytes());
        data.extend(sequence.to_le_bytes());
        data.extend(qpc.to_le_bytes());
        for sample in pcm {
            data.extend(sample.to_le_bytes());
        }
        self.capture.try_send(data).is_ok()
    }
}
/// Read length-prefixed commands and playback PCM until the worker pipe closes.
///
/// Losing the length header requests an orderly shutdown. A lost consumer also ends the loop.
///
/// # Errors
///
/// A truncated body, invalid length, unknown kind or malformed payload is a protocol error.
pub fn read_input(mut source: impl Read, sender: Sender<Input>) -> Result<()> {
    loop {
        let mut length = [0u8; 4];
        if source.read_exact(&mut length).is_err() {
            let _ = sender.send(Input::Control(Command::Shutdown));
            return Ok(());
        }
        let length = u32::from_le_bytes(length) as usize;
        ensure!((2..=MAX_PACKET).contains(&length), "invalid IPC length");
        let mut data = vec![0; length];
        source.read_exact(&mut data)?;
        let message = match data[0] {
            1 => Input::Control(serde_json::from_slice(&data[1..])?),
            2 => {
                ensure!(
                    data.len() >= 9 && (data.len() - 9).is_multiple_of(2),
                    "invalid PCM frame"
                );
                Input::Pcm(
                    u64::from_le_bytes(data[1..9].try_into()?),
                    data[9..]
                        .as_chunks::<2>()
                        .0
                        .iter()
                        .map(|v| i16::from_le_bytes([v[0], v[1]]))
                        .collect(),
                )
            }
            _ => anyhow::bail!("unknown IPC type"),
        };
        if sender.send(message).is_err() {
            return Ok(());
        }
    }
}
/// Flush each outgoing packet and give device events priority over captured audio.
///
/// # Errors
///
/// A closed channel or an unwritable pipe ends the host writer.
pub fn write_output(
    mut sink: impl Write,
    events: Receiver<Vec<u8>>,
    capture: Receiver<Vec<u8>>,
) -> Result<()> {
    loop {
        let packet = crossbeam_channel::select_biased! {
            recv(events)->v=>v?, recv(capture)->v=>v?,
        };
        sink.write_all(&(packet.len() as u32).to_le_bytes())?;
        sink.write_all(&packet)?;
        sink.flush()?;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    fn packet(kind: u8, payload: &[u8]) -> Vec<u8> {
        let mut bytes = ((payload.len() + 1) as u32).to_le_bytes().to_vec();
        bytes.push(kind);
        bytes.extend_from_slice(payload);
        bytes
    }

    /// Given the native audio packet contract,
    /// When large turn IDs and signed samples cross the pipe,
    /// Then framing preserves their full values.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/native/audio-host/src/protocol.rs#L133
    #[test]
    fn full_width_ids_and_signed_pcm_survive_framing() {
        let (tx, rx) = crossbeam_channel::bounded(4);
        let id = u64::MAX - 1;
        let mut bytes = packet(
            1,
            format!(r#"{{"command":"begin","turn_id":{id}}}"#).as_bytes(),
        );
        let mut payload = id.to_le_bytes().to_vec();
        payload.extend_from_slice(&i16::MIN.to_le_bytes());
        payload.extend_from_slice(&i16::MAX.to_le_bytes());
        bytes.extend(packet(2, &payload));
        read_input(Cursor::new(bytes), tx).unwrap();
        assert!(
            matches!(rx.recv().unwrap(), Input::Control(Command::Begin{turn_id}) if turn_id==id)
        );
        assert!(
            matches!(rx.recv().unwrap(), Input::Pcm(turn_id, pcm) if turn_id==id && pcm==[i16::MIN,i16::MAX])
        );
        assert!(matches!(
            rx.recv().unwrap(),
            Input::Control(Command::Shutdown)
        ));
    }

    /// Given the native audio packet contract,
    /// When a malformed packet declares an invalid length or payload,
    /// Then the reader fails before unbounded allocation.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/native/audio-host/src/protocol.rs#L158
    #[test]
    fn malformed_packets_fail_before_unbounded_allocation() {
        for bytes in [
            vec![0, 0, 0, 0],
            (MAX_PACKET as u32 + 1).to_le_bytes().to_vec(),
            packet(2, &[0; 9]),
            packet(99, b"x"),
        ] {
            let (tx, _rx) = crossbeam_channel::bounded(4);
            assert!(read_input(Cursor::new(bytes), tx).is_err());
        }
    }

    /// Given the native audio packet contract,
    /// When the capture queue is full,
    /// Then submission stays nonblocking and timing metadata survives.
    ///
    /// Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/native/audio-host/src/protocol.rs#L171
    #[test]
    fn capture_backpressure_is_nonblocking_and_preserves_timing_metadata() {
        let (events, _events_rx) = crossbeam_channel::bounded(4);
        let (capture, rx) = crossbeam_channel::bounded(1);
        let output = Output { events, capture };
        assert!(output.capture(17, 23, 90000, &[i16::MIN, 0, i16::MAX]));
        assert!(!output.capture(17, 24, 190000, &[0; 160]));
        let bytes = rx.recv().unwrap();
        assert_eq!(bytes[0], 3);
        assert_eq!(u64::from_le_bytes(bytes[1..9].try_into().unwrap()), 17);
        assert_eq!(u64::from_le_bytes(bytes[9..17].try_into().unwrap()), 23);
        assert_eq!(u64::from_le_bytes(bytes[17..25].try_into().unwrap()), 90000);
        assert_eq!(bytes.len(), 31);
    }
}
