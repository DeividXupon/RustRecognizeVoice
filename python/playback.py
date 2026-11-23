"""Saída compartilhada entre as gravações e a voz do assistente."""

import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave

SAMPLE_RATE = 16000


class AudioEnvelope:
    """RMS do PCM em janelas de 40 ms, consultado pela posição da saída."""

    def __init__(self, pcm, rate):
        import numpy as np
        size = max(1, round(rate * .04))
        self.window_seconds = size / rate
        self.levels = []
        for offset in range(0, len(pcm), size):
            block = pcm[offset:offset + size]
            power = float(np.mean(np.square(block, dtype=np.float64)))
            self.levels.append(max(-90.0, min(0.0, 10 * np.log10(max(power, 1e-9)))))
        self.duration = len(pcm) / rate

    def at(self, seconds):
        if seconds <= 0 or seconds > self.duration or not self.levels:
            return -90.0
        # O cursor é o fim dos frames já reproduzidos, não o próximo bloco.
        index = min(len(self.levels) - 1, int(max(0, seconds - 1e-9) / self.window_seconds))
        return self.levels[index]


class PlaybackError(RuntimeError):
    """Falha pública da saída de áudio, sem dados de autenticação."""


class Playback:
    """No WSLg, deixa o PulseAudio drenar o áudio sem o adaptador ALSA."""

    def __init__(self, pcm, rate=SAMPLE_RATE, force_pulse=False):
        self.process = None
        self.thread = None
        self.done = threading.Event()
        self.cancelled = threading.Event()
        self.error = None
        self.label = "sistema"
        self.envelope = AudioEnvelope(pcm, rate)
        self.started_at = time.monotonic()
        self.latency = .1
        if force_pulse or Path("/mnt/wslg/PulseServer").is_socket():
            self.label = "PulseAudio"
            local = Path(".runtime/audio/root/usr/bin/pacat").resolve()
            executable = str(local) if local.is_file() else shutil.which("pacat")
            if not executable:
                raise PlaybackError("Falta pacat para reproduzir sem cortes no WSL. Execute bash scripts/setup-audio-wsl.sh.")
            server = os.environ.get("PULSE_SERVER")
            if not server and Path("/mnt/wslg/PulseServer").is_socket():
                server = "unix:/mnt/wslg/PulseServer"
            self.process = subprocess.Popen([
                executable, *(["--server=" + server] if server else []),
                "--playback", "--raw", "--format=float32le", f"--rate={rate}", "--channels=1",
                "--latency-msec=100", "--client-name=Xupon", "--stream-name=Última gravação",
            ], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

            def feed():
                try:
                    # pacat só encerra após pa_stream_drain: inclui a cauda da fala.
                    _, error = self.process.communicate(pcm.astype("<f4", copy=False).tobytes(), timeout=len(pcm) / rate + 10)
                    if self.process.returncode and not self.cancelled.is_set():
                        self.error = "Falha na reprodução: " + error.decode("utf-8", errors="replace").strip()[-500:]
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.communicate()
                    self.error = "A saída de áudio não terminou de reproduzir no prazo esperado."
                except Exception as error:
                    if not self.cancelled.is_set():
                        self.error = f"Falha na reprodução: {error}"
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
    def voice_level(self):
        # Estes players não expõem cursor remoto; usa a latência solicitada.
        return self.envelope.at(time.monotonic() - self.started_at - self.latency)

    @property
    def active(self):
        if self.process is not None:
            return not self.done.is_set()
        import sounddevice as sd
        return sd.get_stream().active

    def completion_error(self):
        if self.process is not None:
            return self.error
        import sounddevice as sd
        return "Houve interrupções na saída de áudio; tente reproduzir novamente." if sd.get_status() else None

    def stop(self):
        if self.process is not None:
            self.cancelled.set()
            if self.process.poll() is None:
                self.process.terminate()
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
function Emit($event, $message) {
    [Console]::Out.WriteLine((@{event=$event; message=$message} | ConvertTo-Json -Compress))
    [Console]::Out.Flush()
}
function Progress($position) {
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
    # As DLLs instaladas pelo projeto são lidas em memória: o caminho UNC do WSL
    # é classificado como remoto pelo .NET. Não altera a política do Windows.
    [void][Reflection.Assembly]::Load([IO.File]::ReadAllBytes($cfg.core))
    [void][Reflection.Assembly]::Load([IO.File]::ReadAllBytes($cfg.wasapi))
    $enumerator = [NAudio.CoreAudioApi.MMDeviceEnumerator]::new()
    if ($cfg.device) {
        try { $device = $enumerator.GetDevice($cfg.device) }
        catch { throw 'Saida configurada indisponivel. Conecte o fone ou revise config/audio.json.' }
        if ($device.State -ne [NAudio.CoreAudioApi.DeviceState]::Active) {
            throw ('Saida desconectada: ' + $device.FriendlyName + '. Conecte o fone ou revise config/audio.json.')
        }
    } else {
        $device = $enumerator.GetDefaultAudioEndpoint([NAudio.CoreAudioApi.DataFlow]::Render, [NAudio.CoreAudioApi.Role]::Console)
    }
    if ($device.AudioEndpointVolume.Mute) {
        throw ('Saida silenciada no Windows: ' + $device.FriendlyName)
    }
    if ($device.AudioEndpointVolume.MasterVolumeLevelScalar -eq 0) {
        throw ('Volume da saida em 0%: ' + $device.FriendlyName)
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
        if ($timer.Elapsed.TotalSeconds -gt $duration + 5) { throw 'A saida Windows parou de avancar.' }
        Start-Sleep -Milliseconds 20
    }
    if ($cancelled) {
        Emit 'cancelled' 'Reproducao parada.'
    } else {
        if (-not $started -or $played -lt [Math]::Max(0.05, $duration - 0.25)) {
            throw 'O dispositivo encerrou antes de reproduzir o audio completo.'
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


def resolve_playback_backend(preference):
    if preference != "auto":
        return preference
    release = Path("/proc/sys/kernel/osrelease")
    wsl = release.is_file() and "microsoft" in release.read_text().lower()
    return "windows" if wsl else "system"


def playback_log(message):
    print(f"Playback: {message}", file=sys.stderr, flush=True)


def windows_output_device(path=Path("config/audio.json")):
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
        raise PlaybackError("Confira windows_output_device em config/audio.json; use null para a saída padrão.") from error


class WindowsPlayback:
    """WASAPI com confirmação de avanço do dispositivo e cancelamento por arquivo."""

    label = "Windows"

    def __init__(self, path, duration):
        selected_device = windows_output_device()
        executable = shutil.which("powershell.exe")
        if not executable:
            raise PlaybackError("PowerShell do Windows não encontrado")
        libraries = Path(".runtime/windows-audio").resolve()
        for name in ("NAudio.Core.dll", "NAudio.Wasapi.dll"):
            if not (libraries / name).is_file():
                raise PlaybackError("Prepare a saída Windows: python3 scripts/setup-windows-audio.py")
        controls = Path(".runtime/playback").resolve()
        controls.mkdir(parents=True, exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(prefix="player-", dir=controls)
        self.cancel_path = Path(self.directory.name) / "cancel"
        self.done = threading.Event()
        self.ready = threading.Event()
        self.cancelled = threading.Event()
        self.error = None
        self.position_seconds = 0.0
        self.position_updated_at = None
        self.envelope = None
        self.process = None
        self.thread = None
        self.stderr = tempfile.TemporaryFile()
        try:
            def windows_path(value):
                result = subprocess.run(["wslpath", "-w", str(value.resolve())], capture_output=True, text=True, check=True, timeout=3).stdout.strip()
                if not result:
                    raise PlaybackError("Não foi possível converter o caminho para o Windows")
                return result

            config = {"path": windows_path(path), "core": windows_path(libraries / "NAudio.Core.dll"),
                      "wasapi": windows_path(libraries / "NAudio.Wasapi.dll"), "cancel": windows_path(self.cancel_path),
                      "device": selected_device}
            payload = base64.b64encode(json.dumps(config).encode()).decode("ascii")
            script = WINDOWS_PLAYER.replace("__CONFIG_BASE64__", payload)
            encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
            # Sem stdin: o host PowerShell pode consumir/fechar a entrada redirecionada.
            self.process = subprocess.Popen([executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=self.stderr)
            self.thread = threading.Thread(target=self._read_events, daemon=True)
            self.thread.start()
            deadline = time.monotonic() + 5
            while not self.ready.is_set() and not self.done.wait(0.02):
                if time.monotonic() >= deadline:
                    raise PlaybackError("O Windows não confirmou a abertura da saída de áudio em 5 s")
            if self.error or not self.ready.is_set():
                raise PlaybackError(self.error or "O player Windows encerrou sem iniciar o áudio")
            self.deadline = time.monotonic() + duration + 5
        except Exception:
            self.stop()
            raise

    def _read_events(self):
        finished = False
        try:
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
                    self.error = "A reprodução foi cancelada antes do fim"
            code = self.process.wait(timeout=2)
            self.stderr.seek(0)
            detail = self.stderr.read().decode("utf-8", errors="replace").strip()
            if not self.cancelled.is_set() and not self.error and (code or not finished):
                self.error = detail[-500:] or "O player Windows encerrou sem confirmar a reprodução"
        except Exception as error:
            if not self.cancelled.is_set():
                self.error = f"Falha na saída Windows: {error}"
        finally:
            if self.error:
                playback_log(self.error)
            self.done.set()

    @property
    def voice_level(self):
        if (self.envelope is None or self.position_updated_at is None
                or time.monotonic() - self.position_updated_at > .2):
            return -90.0
        return self.envelope.at(self.position_seconds)

    @property
    def active(self):
        if not self.done.is_set() and time.monotonic() > self.deadline:
            self.error = "A saída Windows não concluiu a reprodução no prazo esperado"
            self.stop()
        return not self.done.is_set()

    def completion_error(self):
        return self.error

    def stop(self):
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
        if self.process is not None:
            self.process.stdout.close()
        self.stderr.close()
        self.directory.cleanup()
        self.done.set()


def play_wav(path, backend="auto"):
    """Reproduz o WAV de TTS na taxa original; não passa pelo ALSA do WSL."""
    with wave.open(str(path), "rb") as reader:
        rate = reader.getframerate()
        if reader.getnchannels() != 1 or reader.getsampwidth() != 2:
            raise ValueError("A voz precisa estar em WAV PCM mono de 16 bits.")
        duration = reader.getnframes() / rate
        pcm = reader.readframes(reader.getnframes())
    selected = resolve_playback_backend(backend)
    import numpy as np
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    if selected == "windows":
        # Falha explícita: não volta silenciosamente à saída com cortes do WSL.
        player = WindowsPlayback(Path(path), duration)
        player.envelope = AudioEnvelope(samples, rate)
        return player
    return Playback(samples, rate, force_pulse=selected == "pulse")
