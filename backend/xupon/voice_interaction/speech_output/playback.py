"""Play collected samples and synthesized replies using the selected audio output."""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from xupon.bootstrap.regional import message as localized
from xupon.voice_interaction.devices.ports import FloatSamples

SAMPLE_RATE = 16000


class AudioEnvelope:
    """Index short RMS windows for the terminal voice meter."""

    def __init__(self, pcm: FloatSamples | NDArray[np.float64], rate: int) -> None:
        """Precompute dBFS windows and duration from mono samples and rate in Hz."""
        import numpy as np
        size = max(1, round(rate * .04))
        self.window_seconds = size / rate
        self.levels: list[float] = []
        for offset in range(0, len(pcm), size):
            block = pcm[offset:offset + size]
            power = float(np.mean(np.square(block, dtype=np.float64)))
            self.levels.append(max(-90.0, min(0.0, 10 * np.log10(max(power, 1e-9)))))
        self.duration = len(pcm) / rate

    def at(self, seconds: float) -> float:
        """Return the envelope at a played position in seconds, with a silence floor outside the clip."""
        if seconds <= 0 or seconds > self.duration or not self.levels:
            return -90.0
        # The cursor points to the end of the frames already played.
        index = min(len(self.levels) - 1, int(max(0, seconds - 1e-9) / self.window_seconds))
        return self.levels[index]


class PlaybackError(RuntimeError):
    """Signals that the configured playback device or helper failed."""


class Playback:
    """Own a local system or PulseAudio playback and expose its audible position."""

    def __init__(self, pcm: FloatSamples, rate: int = SAMPLE_RATE, force_pulse: bool = False) -> None:
        """Start the chosen backend and retain playback timing adjusted for device latency."""
        self.process = None
        self.thread = None
        self.done = threading.Event()
        self.cancelled = threading.Event()
        self.error: str | None = None
        self.warning: str | None = None
        self.label = "sistema"
        self.envelope = AudioEnvelope(pcm, rate)
        self.started_at = time.monotonic()
        self.latency = .1
        if force_pulse or Path("/mnt/wslg/PulseServer").is_socket():
            self.label = "PulseAudio"
            local = Path(".runtime/audio/root/usr/bin/pacat").resolve()
            executable = str(local) if local.is_file() else shutil.which("pacat")
            if not executable:
                raise PlaybackError(localized("playback.wsl_playback_requires_pacat_run_bash"))
            server = os.environ.get("PULSE_SERVER")
            if not server and Path("/mnt/wslg/PulseServer").is_socket():
                server = "unix:/mnt/wslg/PulseServer"
            self.process = subprocess.Popen([
                executable, *(["--server=" + server] if server else []),
                "--playback", "--raw", "--format=float32le", f"--rate={rate}", "--channels=1",
                "--latency-msec=100", "--client-name=Xupon", "--stream-name=Xupon Playback",
            ], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

            process = self.process

            def feed() -> None:
                """Feed the PulseAudio subprocess and capture failure text for the owner."""
                try:
                    # pacat exits after pa_stream_drain, which includes the trailing audio.
                    _, error = process.communicate(pcm.astype("<f4", copy=False).tobytes(), timeout=len(pcm) / rate + 10)
                    if process.returncode and not self.cancelled.is_set():
                        self.error = localized("legacy.playback_failed") + error.decode("utf-8", errors="replace").strip()[-500:]
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()
                    self.error = localized("playback.audio_output_did_not_finish_playing")
                except Exception as error:
                    if not self.cancelled.is_set():
                        self.error = localized("playback.playback_failed", error=error)
                finally:
                    self.done.set()

            self.thread = threading.Thread(target=feed, daemon=True)
            self.thread.start()
        else:
            import sounddevice as sd
            sd.play(pcm, samplerate=rate, blocking=False, latency=0.2)
            self.latency = float(sd.get_stream().latency)
            self.started_at = time.monotonic()

    @property
    def position_seconds(self) -> float:
        """Estimate audible seconds from the monotonic start and output latency."""
        # These players use the requested latency to estimate the playback cursor.
        return max(0., time.monotonic() - self.started_at - self.latency)

    @property
    def voice_level(self) -> float:
        """Sample the envelope at the estimated audible position."""
        return self.envelope.at(self.position_seconds)

    @property
    def active(self) -> bool:
        """Report whether the current output is still consuming audio."""
        if self.process is not None:
            return not self.done.is_set()
        import sounddevice as sd
        return bool(sd.get_stream().active)

    def completion_error(self) -> str | None:
        """Report a stored failure or underrun after the output stops."""
        if self.process is not None:
            return self.error
        import sounddevice as sd
        return localized("playback.audio_output_was_interrupted_try_playing") if sd.get_status() else None

    def stop(self) -> None:
        """Interrupt the active backend and release playback resources."""
        if self.process is not None:
            self.cancelled.set()
            if self.process.poll() is None:
                self.process.terminate()
            assert self.thread is not None
            self.thread.join(timeout=2)
            if self.thread.is_alive():
                self.process.kill()
                self.thread.join(timeout=2)
        else:
            import sounddevice as sd
            sd.stop()


WINDOWS_PLAYER = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
# Flush the event before playback continues so the UI receives transitions in order.
function Emit([string]$event, [string]$message) {
    [Console]::Out.WriteLine((@{event=$event; message=$message} | ConvertTo-Json -Compress))
    [Console]::Out.Flush()
}
# The UI synchronizes its audio envelope to the playback cursor in seconds.
function Progress([double]$position) {
    [Console]::Out.WriteLine((@{event='progress'; position_seconds=$position} | ConvertTo-Json -Compress))
    [Console]::Out.Flush()
}
$reader = $null
$output = $null
$device = $null
$enumerator = $null
$code = 0
try {
    $cfg = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__CONFIG_BASE64__')) | ConvertFrom-Json
    # .NET treats a WSL UNC path as remote. Load the installed DLL bytes in memory.
    [void][Reflection.Assembly]::Load([IO.File]::ReadAllBytes($cfg.core))
    [void][Reflection.Assembly]::Load([IO.File]::ReadAllBytes($cfg.wasapi))
    $enumerator = [NAudio.CoreAudioApi.MMDeviceEnumerator]::new()
    if ($cfg.device) {
        try { $device = $enumerator.GetDevice($cfg.device) }
        catch { throw $cfg.messages.unavailable }
        if ($device.State -ne [NAudio.CoreAudioApi.DeviceState]::Active) {
            throw ($cfg.messages.disconnected + $device.FriendlyName + $cfg.messages.check_output)
        }
    } else {
        $device = $enumerator.GetDefaultAudioEndpoint([NAudio.CoreAudioApi.DataFlow]::Render, [NAudio.CoreAudioApi.Role]::Console)
    }
    if ($device.AudioEndpointVolume.Mute) {
        throw ($cfg.messages.muted + $device.FriendlyName)
    }
    if ($device.AudioEndpointVolume.MasterVolumeLevelScalar -eq 0) {
        throw ($cfg.messages.zero_volume + $device.FriendlyName)
    }
    $reader = [NAudio.Wave.WaveFileReader]::new($cfg.path)
    $output = [NAudio.Wave.WasapiOut]::new($device, [NAudio.CoreAudioApi.AudioClientShareMode]::Shared, $true, 200)
    $output.Init($reader)
    $duration = $reader.TotalTime.TotalSeconds
    $cancelled = Test-Path -LiteralPath $cfg.cancel
    $started = $false
    $played = 0.0
    $lastReport = -1.0
    $timer = [Diagnostics.Stopwatch]::StartNew()
    if (-not $cancelled) { $output.Play() }
    while ($output.PlaybackState -eq [NAudio.Wave.PlaybackState]::Playing) {
        if (Test-Path -LiteralPath $cfg.cancel) {
            $cancelled = $true
            $output.Stop()
            break
        }
        $position = $output.GetPosition() / [double]$output.OutputWaveFormat.AverageBytesPerSecond
        $played = [Math]::Max($played, $position)
        if (-not $started -and $played -gt 0) {
            Emit 'started' $device.FriendlyName
            $started = $true
        }
        if ($started -and $timer.Elapsed.TotalSeconds - $lastReport -ge 0.04) {
            Progress $played
            $lastReport = $timer.Elapsed.TotalSeconds
        }
        if ($timer.Elapsed.TotalSeconds -gt $duration + 5) { throw $cfg.messages.stalled }
        Start-Sleep -Milliseconds 20
    }
    if ($cancelled) {
        Emit 'cancelled' 'Reproducao parada.'
    } else {
        if (-not $started -or $played -lt [Math]::Max(0.05, $duration - 0.25)) {
            throw $cfg.messages.stopped
        }
        Emit 'finished' 'Reproducao concluida.'
    }
} catch {
    Emit 'error' $_.Exception.Message
    $code = 1
} finally {
    if ($null -ne $output) { $output.Dispose() }
    if ($null -ne $reader) { $reader.Dispose() }
    if ($null -ne $device) { $device.Dispose() }
    if ($null -ne $enumerator) { $enumerator.Dispose() }
}
exit $code
"""


def resolve_playback_backend(preference: str) -> str:
    """Resolve automatic playback to the native host on WSL or the system output elsewhere."""
    if preference != "auto":
        return preference
    release = Path("/proc/sys/kernel/osrelease")
    wsl = release.is_file() and "microsoft" in release.read_text().lower()
    return "windows" if wsl else "system"


def playback_log(message: str) -> None:
    """Append player diagnostics without interrupting audio on a log failure."""
    print(f"Playback: {message}", file=sys.stderr, flush=True)


def windows_output_device(path: Path = Path("config/audio.json")) -> str | None:
    """Read the optional configured Windows output name and validate its shape."""
    if not path.is_file():
        return None
    try:
        config = json.loads(path.read_text())
        device = config.get("windows_output_device")
        if device is None:
            return None
        if not isinstance(device, str) or not device.strip():
            raise ValueError()
        return device.strip()
    except (OSError, ValueError, AttributeError) as error:
        raise PlaybackError(localized("playback.check_windows_output_device_in_config")) from error


class WindowsPlayback:
    """Follow physical playback progress reported by the Windows helper."""

    label = "Windows"

    def __init__(self, path: Path, duration: float) -> None:
        """Start a helper for a WAV file and bound its lifetime by clip duration in seconds."""
        selected_device = windows_output_device()
        executable = shutil.which("powershell.exe")
        if not executable:
            raise PlaybackError(localized("playback.windows_powershell_was_not_found"))
        libraries = Path(".runtime/windows-audio").resolve()
        for name in ("NAudio.Core.dll", "NAudio.Wasapi.dll"):
            if not (libraries / name).is_file():
                raise PlaybackError(localized("playback.set_up_windows_playback_with_python3"))
        controls = Path(".runtime/playback").resolve()
        controls.mkdir(parents=True, exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(prefix="player-", dir=controls)
        self.cancel_path = Path(self.directory.name) / "cancel"
        self.done = threading.Event()
        self.ready = threading.Event()
        self.cancelled = threading.Event()
        self.error: str | None = None
        self.position_seconds = 0.0
        self.position_updated_at: float | None = None
        self.envelope: AudioEnvelope | None = None
        self.process = None
        self.thread = None
        self.stderr = tempfile.TemporaryFile()
        try:
            def windows_path(value: Path) -> str:
                """Translate a local path into the Windows form accepted by the helper."""
                result = subprocess.run(["wslpath", "-w", str(value.resolve())], capture_output=True, text=True, check=True, timeout=3).stdout.strip()
                if not result:
                    raise PlaybackError(localized("playback.unable_to_convert_the_path_to"))
                return result

            config: dict[str, object] = {"path": windows_path(path), "core": windows_path(libraries / "NAudio.Core.dll"),
                      "wasapi": windows_path(libraries / "NAudio.Wasapi.dll"), "cancel": windows_path(self.cancel_path),
                      "device": selected_device}
            config["messages"] = {name: localized(f"audio.{name}") for name in (
                    'unavailable', 'disconnected', 'check_output', 'muted',
                    'zero_volume', 'stalled', 'stopped',
            )}
            payload = base64.b64encode(json.dumps(config).encode()).decode("ascii")
            script = WINDOWS_PLAYER.replace("__CONFIG_BASE64__", payload)
            encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
            # Avoid stdin because the PowerShell host may consume or close redirected input.
            self.process = subprocess.Popen([executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=self.stderr)
            self.thread = threading.Thread(target=self._read_events, daemon=True)
            self.thread.start()
            deadline = time.monotonic() + 5
            while not self.ready.is_set() and not self.done.wait(0.02):
                if time.monotonic() >= deadline:
                    raise PlaybackError(localized("playback.windows_did_not_confirm_opening_audio"))
            if self.error or not self.ready.is_set():
                raise PlaybackError(self.error or localized("playback.the_windows_player_exited_before_starting"))
            self.deadline = time.monotonic() + duration + 5
        except Exception:
            self.stop()
            raise

    def _read_events(self) -> None:
        """Apply device, position, completion and failure events from the player."""
        finished = False
        try:
            assert self.process is not None and self.process.stdout is not None
            for raw in self.process.stdout:
                event = json.loads(raw.decode("utf-8-sig"))
                kind, message = event.get("event"), str(event.get("message", ""))
                if kind == "progress":
                    position = event.get("position_seconds")
                    if isinstance(position, (int, float)) and self.position_seconds < position < 3600:
                        self.position_seconds = position
                        self.position_updated_at = time.monotonic()
                    continue
                playback_log(f"Windows {kind}: {message}")
                if kind == "started":
                    self.label = "Windows · " + message
                    self.ready.set()
                elif kind == "finished":
                    finished = True
                elif kind == "error":
                    self.error = message
                elif kind == "cancelled" and not self.cancelled.is_set():
                    self.error = localized("playback.playback_was_cancelled_before_completion")
            code = self.process.wait(timeout=2)
            self.stderr.seek(0)
            detail = self.stderr.read().decode("utf-8", errors="replace").strip()
            if not self.cancelled.is_set() and not self.error and (code or not finished):
                self.error = detail[-500:] or localized("playback.the_windows_player_exited_without_confirming")
        except Exception as error:
            if not self.cancelled.is_set():
                self.error = localized("playback.windows_output_failed", error=error)
        finally:
            if self.error:
                playback_log(self.error)
            self.done.set()

    @property
    def voice_level(self) -> float:
        """Return the envelope at the confirmed playhead, falling back to silence if progress stalls."""
        if (self.envelope is None or self.position_updated_at is None
                or time.monotonic() - self.position_updated_at > .2):
            return -90.0
        return self.envelope.at(self.position_seconds)

    @property
    def active(self) -> bool:
        """Report completion and terminate playback that exceeds its deadline."""
        if not self.done.is_set() and time.monotonic() > self.deadline:
            self.error = localized("playback.windows_output_did_not_finish_playback")
            self.stop()
        return not self.done.is_set()

    def completion_error(self) -> str | None:
        """Return the helper's failure once playback has ended."""
        return self.error

    def stop(self) -> None:
        """Signal cancellation, reap the helper and release temporary controls."""
        self.cancelled.set()
        if self.process is not None and self.process.poll() is None:
            self.cancel_path.touch(exist_ok=True)
        if self.thread is not None:
            self.thread.join(timeout=1.5)
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=2)
        if self.thread is not None:
            self.thread.join(timeout=2)
        if self.process is not None and self.process.stdout is not None:
            self.process.stdout.close()
        self.stderr.close()
        self.directory.cleanup()
        self.done.set()


def play_wav(path: Path, backend: str = "auto") -> Playback | WindowsPlayback:
    """Open the WAV and play it through the selected backend, using local fallback in automatic mode."""
    with wave.open(str(path), "rb") as reader:
        rate = reader.getframerate()
        if reader.getnchannels() != 1 or reader.getsampwidth() != 2:
            raise ValueError(localized("playback.speech_audio_must_be_16_bit"))
        duration = reader.getnframes() / rate
        pcm = reader.readframes(reader.getnframes())
    selected = resolve_playback_backend(backend)
    import numpy as np
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    if selected == "windows":
        # Report the failure so the user can diagnose it instead of silently using the glitch-prone
        # WSL output.
        player = WindowsPlayback(Path(path), duration)
        player.envelope = AudioEnvelope(samples, rate)
        return player
    return Playback(samples, rate, force_pulse=selected == "pulse")
