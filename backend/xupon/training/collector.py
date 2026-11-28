"""Capture and manage local WAV training samples through the terminal command protocol."""

from __future__ import annotations

import argparse
import json
import os
import queue
import sys
import threading
import time
import traceback
import uuid
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import TypedDict

from xupon.adapters.wake_word.openwakeword.scorer import predict_frame
from xupon.bootstrap.protocol import WorkerCommand, decode_command, emit
from xupon.bootstrap.regional import message as localized
from xupon.voice_interaction.capture.frames import SAMPLE_RATE, AudioFrames
from xupon.voice_interaction.devices.ports import FloatSamples, PCM16Samples
from xupon.voice_interaction.speech_output.playback import (
    Playback, WindowsPlayback, playback_log, resolve_playback_backend)

TARGET = 200
MAX_SECONDS = 10
MIN_SECONDS = 0.35


class SampleEntry(TypedDict):
    """Public filename and duration in seconds of a verified collection recording."""

    name: str
    duration: float


class Dataset:
    """Own a locked recording directory and validate WAVs before exposing them to the terminal."""

    def __init__(self, directory: str | Path) -> None:
        """Acquire the session lock so two collectors cannot mutate one dataset simultaneously."""
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.state_path = self.directory / ".collection.json"
        self.lock = (self.directory / ".session.lock").open("a+b")
        try:
            if sys.platform == "win32":
                import msvcrt
                self.lock.write(b"0")
                self.lock.flush()
                self.lock.seek(0)
                msvcrt.locking(self.lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            self.lock.close()
            raise RuntimeError(localized("collector.this_folder_is_already_open_in")) from error

    def close(self) -> None:
        """Release the handle holding the collection lock."""
        self.lock.close()

    def samples(self) -> list[SampleEntry]:
        """List valid mono PCM16 WAVs within the supported training duration."""
        entries: list[SampleEntry] = []
        for path in sorted(self.directory.glob("*.wav")):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                with wave.open(str(path), "rb") as wav:
                    if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (1, 2, SAMPLE_RATE, "NONE"):
                        continue
                    duration = wav.getnframes() / SAMPLE_RATE
                    if not MIN_SECONDS <= duration <= MAX_SECONDS:
                        continue
                    entries.append({"name": path.name, "duration": duration})
            except (OSError, EOFError, wave.Error):
                continue
        return entries

    def undo_name(self) -> str | None:
        """Return the saved undo candidate only while its recording is still present."""
        try:
            state = json.loads(self.state_path.read_text())
            name = state.get("undo") if isinstance(state, dict) else None
        except (OSError, ValueError):
            return None
        entries = self.samples()
        return name if entries and name == entries[-1]["name"] else None

    def _state(self, undo: str | None) -> None:
        """Atomically persist the undo target for the active collection."""
        temporary = self.directory / f".state-{uuid.uuid4().hex}.tmp"
        try:
            with temporary.open("x", encoding="utf-8") as output:
                json.dump({"version": 1, "undo": undo}, output)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.state_path)
        finally:
            temporary.unlink(missing_ok=True)

    def save(self, pcm: PCM16Samples) -> str:
        """Validate and save a new recording, then record its filename for undo."""
        import numpy as np

        if len(self.samples()) >= TARGET:
            raise ValueError(localized("collector.the_200_sample_target_has_been"))
        data = np.asarray(pcm)
        if data.ndim != 1 or data.dtype != np.int16:
            raise ValueError(localized("collector.samples_must_be_mono_16_bit"))
        if not MIN_SECONDS * SAMPLE_RATE <= len(data) <= MAX_SECONDS * SAMPLE_RATE:
            raise ValueError(localized("collector.recording_too_short_say_xupon_before"))
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        name = f"sample_{stamp}_{uuid.uuid4().hex[:8]}.wav"
        path = self.directory / name
        temporary = path.with_suffix(".part")
        try:
            with temporary.open("xb") as output:
                with wave.open(output, "wb") as wav:
                    wav.setnchannels(1)
                    wav.setsampwidth(2)
                    wav.setframerate(SAMPLE_RATE)
                    wav.writeframes(data.astype("<i2", copy=False).tobytes())
                output.flush()
                os.fsync(output.fileno())
            # Use a unique name to preserve earlier recordings.
            if path.exists():
                raise FileExistsError(path)
            os.replace(temporary, path)
            try:
                self._state(name)
            except OSError:
                path.unlink()
                raise
            return name
        finally:
            temporary.unlink(missing_ok=True)

    def delete_last(self) -> str:
        """Delete the current undo candidate or report that no recording can be undone."""
        name = self.undo_name()
        if name is None:
            raise ValueError(localized("collector.deletion_is_locked_record_a_new"))
        # Consume undo permission before removal so a restart cannot enable a chain of deletions.
        self._state(None)
        try:
            (self.directory / name).unlink()
        except OSError:
            self._state(name)
            raise
        return name

    def delete_sample(self, name: object) -> str:
        """Delete only a validated dataset entry and keep undo state consistent on failure."""
        if not isinstance(name, str) or name not in {entry['name'] for entry in self.samples()}:
            raise ValueError(localized("collector.the_selected_recording_is_no_longer"))
        undo = self.undo_name()
        if name == undo:
            self._state(None)
        try:
            (self.directory / name).unlink()
        except OSError:
            if name == undo:
                self._state(undo)
            raise
        return name

    def read(self, name: str) -> PCM16Samples:
        """Read mono 16 kHz samples only from a recording still listed by this dataset."""
        import numpy as np

        if name not in {entry["name"] for entry in self.samples()}:
            raise ValueError(localized("collector.the_selected_recording_is_no_longer"))
        with wave.open(str(self.directory / name), "rb") as wav:
            return np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").copy()

    def publish(self) -> None:
        """Publish the recording list and undo eligibility together."""
        emit("collection_state", samples=self.samples(), undo=self.undo_name(), directory=str(self.directory))


class Capture:
    """Collect bounded training audio and preserve capture failures for the owner."""
    def __init__(self, device: int | None, clean_audio: bool = False) -> None:
        """Open PortAudio, validate channel settings and bind a resampler for the device's native rate."""
        import sounddevice as sd

        info = sd.query_devices(device, "input")
        self.device = str(info["name"])
        rate = int(info["default_samplerate"])
        channels = 1
        try:
            sd.check_input_settings(device=device, channels=channels, samplerate=rate, dtype="float32")
        except sd.PortAudioError:
            channels = min(2, int(info["max_input_channels"]))
            sd.check_input_settings(device=device, channels=channels, samplerate=rate, dtype="float32")
        self.audio = AudioFrames(rate, clean_audio=clean_audio)
        self.queue: queue.Queue[FloatSamples] = queue.Queue(maxsize=128)
        self.overflow = threading.Event()
        self.audio_error = ""
        self.parts: list[PCM16Samples] = []
        self.length = 0
        self.last_audio = time.monotonic()

        def callback(data: FloatSamples, _count: int, _time: object, status: object) -> None:
            """Copy callback-owned memory and signal overflow without blocking the audio thread."""
            if status:
                self.audio_error = str(status)
                self.overflow.set()
            try:
                self.queue.put_nowait(data.copy())
            except queue.Full:
                self.audio_error = localized("collector.capture_queue_full")
                self.overflow.set()

        self.stream = sd.InputStream(device=device, samplerate=rate, channels=channels,
                                     dtype="float32", blocksize=round(rate * 0.02), latency=0.2, callback=callback)
        try:
            self.stream.start()
        except Exception:
            self.stream.close()
            self.audio.close()
            raise

    def _append(self, frame: PCM16Samples) -> None:
        """Retain samples within the recording duration limit."""
        frame = frame[:MAX_SECONDS * SAMPLE_RATE - self.length]
        if len(frame):
            self.parts.append(frame)
            self.length += len(frame)

    def poll(self, drain: bool = False) -> None:
        """Drain queued device blocks and detect stalls or overflow before accepting more samples."""
        if self.overflow.is_set():
            raise RuntimeError(localized("collector.audio_was_lost_the_sample_was", audio_error=self.audio_error))
        # Bound the batch so terminal commands stay responsive.
        for _ in range(128 if drain else 24):
            try:
                samples = self.queue.get_nowait()
            except queue.Empty:
                break
            self.last_audio = time.monotonic()
            for frame in self.audio.push(samples):
                self._append(frame)
                level, _ = predict_frame(None, frame)
                emit("frame", level_db=level, score=None)
        if time.monotonic() - self.last_audio > 5:
            raise RuntimeError(localized("collector.the_microphone_stopped_sending_audio_the"))

    def close(self) -> None:
        """Stop the active stream before reading its final buffered samples."""
        try:
            self.stream.stop()
        finally:
            self.stream.close()

    def finish(self) -> PCM16Samples:
        """Drain the device and resampler and return the completed mono recording."""
        import numpy as np

        try:
            self.close()
            self.poll(drain=True)
            self._append(self.audio.finish())
            return np.concatenate(self.parts) if self.parts else np.empty(0, dtype=np.int16)
        finally:
            self.audio.close()

    def discard(self) -> None:
        """Release capture and cleaning resources without committing the recording."""
        try:
            self.close()
        finally:
            self.audio.close()


def play(dataset: Dataset, name: str, backend: str = "auto") -> Playback | WindowsPlayback:
    """Play a selected recording, preserving explicit backend choice and allowing automatic fallback."""
    import numpy as np

    samples = dataset.read(name)
    preference = backend
    backend = resolve_playback_backend(preference)
    fallback = None
    if backend == "windows":
        try:
            return WindowsPlayback(dataset.directory / name, len(samples) / SAMPLE_RATE)
        except Exception as error:
            playback_log(str(error))
            if preference != "auto":
                raise
            fallback = localized("collector.windows_audio_is_unavailable_playing_through")
            playback_log(fallback)
            backend = "pulse"
    import sounddevice as sd
    import soxr

    pcm = samples.astype(np.float32) / 32768.0
    # Fade playback edges to prevent clicks while preserving the saved WAV samples.
    ramp_size = min(80, len(pcm) // 2)
    ramp = np.linspace(0.0, 1.0, ramp_size, dtype=np.float32)
    pcm[:ramp_size] *= ramp
    pcm[-ramp_size:] *= ramp[::-1]
    info = sd.query_devices(kind="output")
    rate = int(info["default_samplerate"])
    if rate != SAMPLE_RATE:
        pcm = soxr.resample(pcm, SAMPLE_RATE, rate)
    player = Playback(pcm, rate, force_pulse=backend == "pulse")
    player.warning = fallback
    return player


def main() -> None:
    """Own the collection session and process terminal commands until shutdown."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples-dir", type=Path, required=True)
    parser.add_argument("--device", type=int)
    parser.add_argument("--raw-audio", action="store_true")
    parser.add_argument("--denoise", action="store_true")
    parser.add_argument("--playback-backend", choices=("auto", "windows", "pulse"), default="auto")
    args = parser.parse_args()
    commands: queue.Queue[WorkerCommand] = queue.Queue()

    def read_commands() -> None:
        """Queue validated terminal input independently of device polling."""
        for line in sys.stdin:
            try:
                command = decode_command(line)
                commands.put(command)
            except ValueError:
                pass
        commands.put({"command": "shutdown"})

    threading.Thread(target=read_commands, daemon=True).start()
    dataset = Dataset(args.samples_dir)
    capture: Capture | None = None
    playing = None
    playback: Playback | WindowsPlayback | None = None

    def notice(message: str, error: bool = False) -> None:
        """Publish an informational or error notice to the collection panel."""
        emit("notice", message=message, error=error)

    def finish() -> None:
        """Finalize the active capture and publish the refreshed recording list."""
        nonlocal capture
        current, capture = capture, None
        if current is None:
            return
        try:
            name = dataset.save(current.finish())
            notice(localized("collector.sample_saved", name=name))
        finally:
            emit("capture_state", recording=False, device=current.device)
            dataset.publish()

    def stop_playback() -> None:
        """Stop any preview before changing collection state."""
        nonlocal playing, playback
        if playback is not None:
            playback.stop()
            playback = None
            playing = None
            emit("playback_state", playing=None)

    try:
        dataset.publish()
        clean_audio = args.denoise and not args.raw_audio
        output = localized("collector.auto") if args.playback_backend == "auto" else args.playback_backend
        notice(localized("collector.left_click_starts_or_stops_recording") + (localized("collector.filter_enabled") if clean_audio else localized("collector.unfiltered_audio")) + localized("collector.output", output=output))
        while True:
            try:
                command = commands.get(timeout=0.02)
            except queue.Empty:
                command = None
            if command is not None:
                try:
                    if command["command"] == "shutdown":
                        stop_playback()
                        if capture is not None:
                            finish()
                        emit("stopped")
                        return
                    if command["command"] == "start":
                        if capture is not None:
                            raise ValueError(localized("collector.a_recording_is_already_in_progress"))
                        stop_playback()
                        if len(dataset.samples()) >= TARGET:
                            raise ValueError(localized("collector.the_200_sample_target_has_been"))
                        capture = Capture(args.device, clean_audio=clean_audio)
                        emit("capture_state", recording=True, device=capture.device)
                        notice(localized("collector.recording_say_xupon_click_again_to"))
                    elif command["command"] == "stop":
                        if capture is not None:
                            finish()
                        else:
                            raise ValueError(localized("collector.no_recording_is_in_progress"))
                    elif command["command"] == "delete_last":
                        if capture is not None:
                            raise ValueError(localized("collector.stop_recording_before_deleting_the_last"))
                        stop_playback()
                        dataset.delete_last()
                        dataset.publish()
                        notice(localized("collector.last_sample_deleted_record_another_to"))
                    elif command["command"] == "delete_sample":
                        if capture is not None:
                            raise ValueError(localized("collector.stop_recording_before_deleting_a_sample"))
                        stop_playback()
                        name = dataset.delete_sample(command["name"])
                        dataset.publish()
                        notice(localized("collector.recording_deleted", name=name))
                    elif command["command"] == "play":
                        if capture is not None:
                            raise ValueError(localized("collector.stop_recording_before_playing_audio"))
                        stop_playback()
                        name = command["name"]
                        playback = play(dataset, name, args.playback_backend)
                        playing = name
                        emit("playback_state", playing=playing)
                        notice(getattr(playback, "warning", None) or localized("collector.playing", name=name, label=playback.label))
                    elif command["command"] == "stop_playback":
                        stop_playback()
                        notice(localized("collector.playback_stopped"))
                    elif command["command"] == "list":
                        dataset.publish()
                    else:
                        raise ValueError(localized("collector.unknown_collection_command"))
                except Exception as error:
                    traceback.print_exc(file=sys.stderr)
                    dataset.publish()
                    notice(str(error), error=True)
                    if command["command"] == "shutdown":
                        emit("stopped")
                        return

            if capture is not None:
                try:
                    capture.poll()
                    if capture.length >= MAX_SECONDS * SAMPLE_RATE:
                        finish()
                except Exception as error:
                    if capture is not None:
                        capture.discard()
                        capture = None
                    emit("capture_state", recording=False, device="—")
                    notice(str(error), error=True)
            if playback is not None:
                if not playback.active:
                    failure = playback.completion_error()
                    warning = getattr(playback, "warning", None)
                    stop_playback()
                    notice(failure or (localized("collector.playback_completed_on_linux_because_windows") if warning else localized("collector.playback_completed")), error=failure is not None)
    finally:
        if capture is not None:
            capture.discard()
        stop_playback()
        dataset.close()


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        pass
    except Exception as error:
        traceback.print_exc(file=sys.stderr)
        emit("error", message=localized("collector.collection_unavailable", error=error))
        sys.exit(1)
