"""Coleta WAV local controlada pelo painel Rust via JSON Lines em stdin/stdout."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import queue
import sys
import threading
import time
import traceback
import uuid
import wave

from worker import AudioFrames, SAMPLE_RATE, emit, predict_frame
from playback import Playback, WindowsPlayback, playback_log, resolve_playback_backend

TARGET = 200
MAX_SECONDS = 10
MIN_SECONDS = 0.35


class Dataset:
    """O direito de excluir aponta a um arquivo, nunca a uma pilha de gravações."""

    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.state_path = self.directory / ".collection.json"
        self.lock = (self.directory / ".session.lock").open("a+b")
        try:
            if os.name == "nt":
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
            raise RuntimeError("Esta pasta já está aberta em outro coletor") from error

    def close(self):
        self.lock.close()

    def samples(self):
        entries = []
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

    def undo_name(self):
        try:
            state = json.loads(self.state_path.read_text())
            name = state.get("undo") if isinstance(state, dict) else None
        except (OSError, ValueError):
            return None
        entries = self.samples()
        return name if entries and name == entries[-1]["name"] else None

    def _state(self, undo):
        temporary = self.directory / f".state-{uuid.uuid4().hex}.tmp"
        try:
            with temporary.open("x", encoding="utf-8") as output:
                json.dump({"version": 1, "undo": undo}, output)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.state_path)
        finally:
            temporary.unlink(missing_ok=True)

    def save(self, pcm):
        import numpy as np

        if len(self.samples()) >= TARGET:
            raise ValueError("Meta de 200 amostras atingida")
        data = np.asarray(pcm)
        if data.ndim != 1 or data.dtype != np.int16:
            raise ValueError("A amostra precisa ser PCM mono de 16 bits")
        if not MIN_SECONDS * SAMPLE_RATE <= len(data) <= MAX_SECONDS * SAMPLE_RATE:
            raise ValueError("Gravação muito curta. Fale Xupon antes de parar (mínimo 0,35 s).")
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
            # Nome único; nunca substitui uma gravação anterior.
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

    def delete_last(self):
        name = self.undo_name()
        if name is None:
            raise ValueError("Exclusão bloqueada. Grave uma nova amostra para liberar outra exclusão.")
        # Consome a permissão antes de remover: nem reiniciar libera exclusões em cadeia.
        self._state(None)
        try:
            (self.directory / name).unlink()
        except OSError:
            self._state(name)
            raise
        return name

    def read(self, name):
        import numpy as np

        if name not in {entry["name"] for entry in self.samples()}:
            raise ValueError("A gravação selecionada não existe na coleção")
        with wave.open(str(self.directory / name), "rb") as wav:
            return np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").copy()

    def publish(self):
        emit("collection_state", samples=self.samples(), undo=self.undo_name(), directory=str(self.directory))


class Capture:
    def __init__(self, device, clean_audio=False):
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
        self.queue = queue.Queue(maxsize=128)
        self.overflow = threading.Event()
        self.audio_error = ""
        self.parts = []
        self.length = 0
        self.last_audio = time.monotonic()

        def callback(data, _count, _time, status):
            if status:
                self.audio_error = str(status)
                self.overflow.set()
            try:
                self.queue.put_nowait(data.copy())
            except queue.Full:
                self.audio_error = "fila de captura cheia"
                self.overflow.set()

        self.stream = sd.InputStream(device=device, samplerate=rate, channels=channels,
                                     dtype="float32", blocksize=round(rate * 0.02), latency=0.2, callback=callback)
        try:
            self.stream.start()
        except Exception:
            self.stream.close()
            self.audio.close()
            raise

    def _append(self, frame):
        frame = frame[:MAX_SECONDS * SAMPLE_RATE - self.length]
        if len(frame):
            self.parts.append(frame)
            self.length += len(frame)

    def poll(self, drain=False):
        if self.overflow.is_set():
            raise RuntimeError(f"Houve perda de áudio ({self.audio_error}). A amostra foi descartada; tente gravar novamente.")
        # Lote limitado mantém os comandos responsivos.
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
            raise RuntimeError("O microfone parou de enviar áudio. A amostra não foi salva.")

    def close(self):
        try:
            self.stream.stop()
        finally:
            self.stream.close()

    def finish(self):
        import numpy as np

        try:
            self.close()
            self.poll(drain=True)
            self._append(self.audio.finish())
            return np.concatenate(self.parts) if self.parts else np.empty(0, dtype=np.int16)
        finally:
            self.audio.close()

    def discard(self):
        try:
            self.close()
        finally:
            self.audio.close()


def play(dataset, name, backend="auto"):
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
            fallback = "Windows indisponível; reproduzindo pela saída Linux."
            playback_log(fallback)
            backend = "pulse"
    import sounddevice as sd
    import soxr

    pcm = samples.astype(np.float32) / 32768.0
    # Evita estalos ao ligar/desligar a reprodução, sem modificar o WAV salvo.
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples-dir", type=Path, required=True)
    parser.add_argument("--device", type=int)
    parser.add_argument("--raw-audio", action="store_true")
    parser.add_argument("--denoise", action="store_true")
    parser.add_argument("--playback-backend", choices=("auto", "windows", "pulse"), default="auto")
    args = parser.parse_args()
    commands = queue.Queue()

    def read_commands():
        for line in sys.stdin:
            try:
                command = json.loads(line)
                if isinstance(command, dict):
                    commands.put(command)
            except ValueError:
                pass
        commands.put({"command": "shutdown"})

    threading.Thread(target=read_commands, daemon=True).start()
    dataset = Dataset(args.samples_dir)
    capture = None
    playing = None
    playback = None

    def notice(message, error=False):
        emit("notice", message=message, error=error)

    def finish():
        nonlocal capture
        current, capture = capture, None
        try:
            name = dataset.save(current.finish())
            notice(f"Amostra salva: {name}")
        finally:
            emit("capture_state", recording=False, device=current.device)
            dataset.publish()

    def stop_playback():
        nonlocal playing, playback
        if playback is not None:
            playback.stop()
            playback = None
            playing = None
            emit("playback_state", playing=None)

    try:
        dataset.publish()
        clean_audio = args.denoise and not args.raw_audio
        output = "automática" if args.playback_backend == "auto" else args.playback_backend
        notice("Esquerdo grava/para. " + ("Filtro ativo." if clean_audio else "Áudio sem filtro.") + f" Saída: {output}.")
        while True:
            try:
                command = commands.get(timeout=0.02)
            except queue.Empty:
                command = None
            if command is not None:
                action = command.get("command")
                try:
                    if action == "shutdown":
                        stop_playback()
                        if capture is not None:
                            finish()
                        emit("stopped")
                        return
                    if action == "start":
                        if capture is not None:
                            raise ValueError("Já existe uma gravação em andamento")
                        stop_playback()
                        if len(dataset.samples()) >= TARGET:
                            raise ValueError("Meta de 200 amostras atingida")
                        capture = Capture(args.device, clean_audio=clean_audio)
                        emit("capture_state", recording=True, device=capture.device)
                        notice("Gravando… diga Xupon. Clique novamente para parar e salvar (máximo 10 s).")
                    elif action == "stop":
                        if capture is not None:
                            finish()
                        else:
                            raise ValueError("Não há gravação em andamento")
                    elif action == "delete_last":
                        if capture is not None:
                            raise ValueError("Pare a gravação antes de excluir a última amostra")
                        stop_playback()
                        dataset.delete_last()
                        dataset.publish()
                        notice("Última amostra apagada. Grave outra para liberar uma nova exclusão.")
                    elif action == "play":
                        if capture is not None:
                            raise ValueError("Pare a gravação antes de reproduzir um áudio")
                        stop_playback()
                        name = command.get("name")
                        playback = play(dataset, name, args.playback_backend)
                        playing = name
                        emit("playback_state", playing=playing)
                        notice(getattr(playback, "warning", None) or f"Reproduzindo: {name} · {playback.label}")
                    elif action == "stop_playback":
                        stop_playback()
                        notice("Reprodução parada.")
                    elif action == "list":
                        dataset.publish()
                    else:
                        raise ValueError("Comando de coleta desconhecido")
                except Exception as error:
                    traceback.print_exc(file=sys.stderr)
                    dataset.publish()
                    notice(str(error), error=True)
                    if action == "shutdown":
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
                    error = playback.completion_error()
                    warning = getattr(playback, "warning", None)
                    stop_playback()
                    notice(error or ("Reprodução concluída pela saída Linux; Windows indisponível." if warning else "Reprodução concluída."), error=error is not None)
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
        emit("error", message=f"Coleta indisponível: {error}")
        sys.exit(1)
