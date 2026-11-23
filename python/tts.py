"""ElevenLabs com a voz do Xupon; credencial local e reprodução cancelável."""

import io
import json
import math
import os
from pathlib import Path
import queue
import re
import tempfile
import threading
import time
from urllib.parse import urlsplit
import wave

import requests

from playback import PlaybackError, play_wav
from reactions import prepare_speech

MAX_AUDIO_BYTES = 12_000_000
ECHO_TAIL_S = 0.35
TTS_ENDPOINT = "https://api.elevenlabs.io/v1/text-to-speech/"


class VoiceError(Exception):
    """Mensagem pública, sem credenciais ou corpo de erro da API."""


class Cancelled(Exception):
    pass


def validate_wav(audio):
    try:
        if not audio or len(audio) > MAX_AUDIO_BYTES:
            raise ValueError()
        with wave.open(io.BytesIO(audio), "rb") as reader:
            frames = reader.getnframes()
            if (audio[:4] != b"RIFF" or int.from_bytes(audio[4:8], "little") + 8 != len(audio)
                    or reader.getcomptype() != "NONE" or reader.getnchannels() != 1
                    or reader.getsampwidth() != 2 or reader.getframerate() != 24000
                    or not 1 <= frames <= 24000 * 240
                    or len(reader.readframes(frames)) != frames * 2):
                raise ValueError()
    except (ValueError, wave.Error, EOFError) as error:
        raise VoiceError("O serviço de voz retornou um áudio inválido.") from error
    return audio


def load_voice_config():
    try:
        config = json.loads(Path("config/tts.json").read_text())
        if (config["provider"] != "elevenlabs"
                or config["model"] not in ("eleven_v4", "eleven_v3")
                or not isinstance(config["voice_id"], str)
                or not re.fullmatch(r"[A-Za-z0-9]{1,128}", config["voice_id"])
                or not isinstance(config["language_code"], str)
                or not re.fullmatch(r"[a-z]{2}", config["language_code"])
                or not isinstance(config["api_key_file"], str) or not config["api_key_file"].strip()
                or type(config["stability"]) not in (int, float)
                or config["stability"] not in (0, 0.5, 1)
                or not isinstance(config["base_direction"], str)
                or not 1 <= len(config["base_direction"]) <= 240
                or any(char in config["base_direction"] for char in "[]\r\n")):
            raise ValueError()
        return config
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise VoiceError("Confira a configuração ElevenLabs em config/tts.json.") from error


def validate_api_key(key):
    key = key.strip()
    if not 8 <= len(key) <= 4096 or any(char.isspace() for char in key) or not key.isascii():
        raise VoiceError("A chave ElevenLabs é inválida. Execute .venv/bin/python scripts/setup-elevenlabs.py.")
    return key


def load_api_key(config):
    if "ELEVENLABS_API_KEY" in os.environ:
        return validate_api_key(os.environ["ELEVENLABS_API_KEY"])
    try:
        with Path(config["api_key_file"]).expanduser().open() as source:
            return validate_api_key(source.read(4097))
    except (OSError, UnicodeError) as error:
        raise VoiceError("Configure a chave ElevenLabs: .venv/bin/python scripts/setup-elevenlabs.py.") from error


def elevenlabs_error(status):
    return {
        400: "O ElevenLabs recusou a voz ou as configurações. Confira config/tts.json.",
        401: "Confira a chave ElevenLabs e a permissão Text to Speech.",
        402: "Confira o plano e os créditos de síntese no ElevenLabs.",
        403: "O ElevenLabs não autorizou a operação. Confira as permissões da chave e o acesso à voz/modelo.",
        404: "Voz ou modelo não encontrado no ElevenLabs. Confira o ID e o workspace da chave.",
        422: "Configuração de voz inválida para o ElevenLabs. Confira config/tts.json.",
        429: "Limite de uso do ElevenLabs atingido. A resposta em texto continua disponível.",
    }.get(status, "O serviço de voz ElevenLabs está indisponível.")


class ElevenLabsVoice:
    def synthesize(self, text, cancelled):
        if cancelled.is_set():
            raise Cancelled()
        config = load_voice_config()
        if not text.strip() or len(text.encode("utf-8")) > 4000:
            raise VoiceError("O texto ultrapassou o limite de voz; a resposta continua disponível no painel.")
        spoken, speech = prepare_speech(text)
        if not spoken:
            raise VoiceError("A resposta não contém texto para falar.")
        return self._request(speech, cancelled, config)

    def synthesize_preset(self, script, cancelled):
        """Roteiro local explícito, com tags nativas e interjeições curtas."""
        if cancelled.is_set():
            raise Cancelled()
        if not script.strip() or len(script) > 600:
            raise VoiceError("Roteiro de áudio de espera inválido.")
        return self._request(script, cancelled, load_voice_config())

    def _request(self, speech, cancelled, config):
        speech = f"[{config['base_direction']}] {speech}"
        if len(speech) > 5000:
            raise VoiceError("A resposta ultrapassou o limite de voz com as reações.")
        key = load_api_key(config)
        if cancelled.is_set():
            raise Cancelled()
        try:
            with requests.post(
                TTS_ENDPOINT + config["voice_id"],
                headers={"xi-api-key": key, "Accept": "audio/wav"},
                params={"output_format": "wav_24000"},
                json={"text": speech, "model_id": config["model"],
                      "language_code": config["language_code"],
                      "voice_settings": {"stability": config["stability"]}},
                timeout=(5, 40), allow_redirects=False, stream=True,
            ) as response:
                if cancelled.is_set():
                    raise Cancelled()
                if response.status_code != 200:
                    raise VoiceError(elevenlabs_error(response.status_code))
                audio = bytearray()
                for chunk in response.iter_content(chunk_size=65536):
                    if cancelled.is_set():
                        raise Cancelled()
                    if len(audio) + len(chunk) > MAX_AUDIO_BYTES:
                        raise VoiceError("O áudio do ElevenLabs ultrapassou o limite permitido.")
                    audio.extend(chunk)
                if cancelled.is_set():
                    raise Cancelled()
                return validate_wav(bytes(audio))
        except requests.Timeout as error:
            raise VoiceError("O ElevenLabs demorou para gerar a voz.") from error
        except requests.RequestException as error:
            raise VoiceError("Sem conexão com o serviço de voz ElevenLabs.") from error


class VoiceRequest:
    def __init__(self, request_id, delay_s):
        self.id = request_id
        self.cancelled = threading.Event()
        self.ready = threading.Event()
        self.deadline = time.monotonic() + delay_s
        self.started = False
        self.research_started = threading.Event()
        self.research_failed = False
        self.research_found = threading.Event()
        self.found_done = threading.Event()
        self.found_done.set()
        self.final_playback_started = False
        self.metered = False


def research_loop_pcm(clip):
    """Aplica o volume do efeito local sem alterar o arquivo original."""
    import numpy as np
    with wave.open(str(clip["path"]), "rb") as source:
        if (source.getframerate() != 24000 or source.getnchannels() != 1
                or source.getsampwidth() != 2 or not 0 < source.getnframes() <= 24000 * 240):
            raise VoiceError("O som de pesquisa precisa ser WAV PCM mono de 24 kHz.")
        frames = source.getnframes()
        pcm = source.readframes(frames)
    gain = clip.get("gain", .22)
    if (type(gain) not in (int, float) or not 0 <= gain <= 1
            or len(pcm) != frames * 2 or not pcm):
        raise VoiceError("O som de pesquisa está inválido.")
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    return np.rint(samples * gain).clip(-32768, 32767).astype("<i2").tobytes()


def has_research_sources(sources):
    """O aviso só acompanha uma pesquisa concluída com alguma fonte web."""
    if not isinstance(sources, list):
        return False
    for source in sources:
        if not isinstance(source, dict) or not isinstance(source.get("url"), str):
            continue
        try:
            url = urlsplit(source["url"])
            if url.scheme in ("http", "https") and url.hostname:
                return True
        except ValueError:
            continue
    return False


class VoiceWorker:
    """Síntese em paralelo à espera; um único player, cancelamento e guarda de eco."""

    def __init__(self, api, emit, backend="auto", player_factory=play_wav, waiting_bank=None):
        self.api, self.emit, self.backend = api, emit, backend
        self.player_factory = player_factory
        self.waiting_bank = waiting_bank
        self.jobs = queue.Queue(maxsize=1)
        self.waiting_jobs = queue.Queue(maxsize=1)
        self.found_jobs = queue.Queue(maxsize=1)
        self.results = queue.Queue()
        self.level_lock = threading.Lock()
        self.latest_level = None
        self.stopped = threading.Event()
        self.output_active = threading.Event()
        self.output_lock = threading.Lock()
        self.play_lock = threading.Lock()
        self.muted_until = 0.0
        self.request_id = None
        self.request = None
        self.last_id = 0
        self.thread = threading.Thread(target=self._run, name="xupon-voice", daemon=True)
        self.waiting_thread = threading.Thread(target=self._run_waiting, name="xupon-waiting", daemon=True)
        self.found_thread = threading.Thread(target=self._run_found, name="xupon-found", daemon=True)
        self.thread.start()
        self.waiting_thread.start()
        self.found_thread.start()

    @property
    def muted(self):
        return self.output_active.is_set() or time.monotonic() < self.muted_until

    def begin(self, request_id):
        """Inicia a espera assim que há um pedido completo, antes de chamar o Gemini."""
        if self.stopped.is_set() or request_id <= self.last_id:
            return False
        self.cancel()
        self.last_id = self.request_id = request_id
        self.request = VoiceRequest(request_id, self.waiting_bank.delay_s if self.waiting_bank else 0)
        self.emit("voice", id=request_id, phase="generating")
        if self.waiting_bank:
            self.waiting_jobs.put_nowait(self.request)
        return True

    def start(self, request_id, text):
        if self.stopped.is_set() or not text.strip():
            return False
        if request_id != self.request_id and not self.begin(request_id):
            return False
        request = self.request
        if request.started:
            return False
        request.started = True
        self.jobs.put_nowait((request, text.strip()))
        return True

    def note_research(self, request_id, phase, sources=None):
        request = self.request
        if (request is None or request_id != self.request_id or request.cancelled.is_set()
                or self.stopped.is_set() or phase not in ("searching", "done", "error")):
            return False
        request.research_failed = phase == "error"
        request.research_started.set()
        if (phase == "done" and has_research_sources(sources)
                and not request.research_found.is_set()
                and not request.final_playback_started):
            request.research_found.set()
            clip = self.waiting_bank.research_found_clip() if self.waiting_bank else None
            if clip is not None:
                # A síntese final pode prosseguir; somente sua reprodução
                # aguarda esse aviso curto, nunca o loop de fundo.
                request.found_done.clear()
                self.found_jobs.put_nowait((request, clip))
        return True

    def cancel(self, notify=False):
        request_id = self.request_id
        if self.request is not None:
            self.request.cancelled.set()
            self.request.ready.set()
            self.request.found_done.set()
            self._reset_level(self.request)
        self.request_id = None
        self.request = None
        for jobs in (self.jobs, self.waiting_jobs, self.found_jobs):
            try:
                jobs.get_nowait()
            except queue.Empty:
                pass
        if notify and request_id is not None:
            self.emit("voice", id=request_id, phase="cancelled")

    def _publish(self, request, phase, **fields):
        if not request.cancelled.is_set() and not self.stopped.is_set():
            self.results.put(dict(id=request.id, phase=phase, **fields))

    def _publish_level(self, request, level_db, playing):
        if request.cancelled.is_set() or self.stopped.is_set() or not math.isfinite(level_db):
            return
        with self.level_lock:
            request.metered = True
            self.latest_level = dict(id=request.id, level_db=max(-90.0, min(0.0, level_db)),
                                     playing=playing)

    def _reset_level(self, request):
        with self.level_lock:
            if self.latest_level is not None and self.latest_level["id"] == request.id:
                self.latest_level = None
            metered, request.metered = request.metered, False
        if metered:
            self.emit("voice_level", id=request.id, level_db=-90.0, playing=False)

    def _play(self, path, request, clip=None):
        # Síntese pode terminar durante um preset. A fala final aguarda seu fim,
        # sem sobreposição, mantendo a captura e a interface em outras threads.
        with self.play_lock:
            with self.output_lock:
                found = clip is not None and clip.get("purpose") == "research_found"
                if (request.cancelled.is_set() or self.stopped.is_set()
                        or (clip is not None and not found and (request.ready.is_set()
                                                               or request.research_found.is_set()))
                        or (found and (request.research_failed or request.final_playback_started))
                        or (clip is not None and clip.get("purpose") == "research"
                            and (request.started or request.research_failed))):
                    return False
                if clip is None:
                    request.final_playback_started = True
                self.output_active.set()
            player = None
            try:
                player = self.player_factory(path, self.backend)
                if clip is not None:
                    self.waiting_bank.played(clip)
                    self._publish(request, "waiting", message=clip["label"])
                else:
                    self._publish(request, "playing")
                next_level = 0.0
                while not request.cancelled.wait(0.02) and not self.stopped.is_set() and player.active:
                    now = time.monotonic()
                    if now >= next_level:
                        level = getattr(player, "voice_level", None)
                        if isinstance(level, (int, float)):
                            self._publish_level(request, level, True)
                        next_level = now + .04
                if not request.cancelled.is_set() and not self.stopped.is_set():
                    error = player.completion_error()
                    if error:
                        raise VoiceError("Falha na reprodução: " + error[:300])
                return True
            finally:
                try:
                    if player is not None:
                        player.stop()
                finally:
                    if request.metered:
                        self._publish_level(request, -90.0, False)
                    self.muted_until = time.monotonic() + ECHO_TAIL_S
                    self.output_active.clear()
                    if clip is not None:
                        # Publica ainda sob o lock: nunca chega depois de "playing".
                        self._publish(request, "generating")

    def _run_waiting(self):
        while not self.stopped.is_set():
            try:
                request = self.waiting_jobs.get(timeout=0.1)
            except queue.Empty:
                continue
            # ready acorda também em erro/cancelamento, sem ficar preso no timer antigo.
            if request.ready.wait(max(0, request.deadline - time.monotonic())):
                continue
            if request.cancelled.is_set() or self.stopped.is_set():
                continue
            if request.research_found.is_set():
                continue
            clip = self.waiting_bank.choose()
            if clip is None:
                continue
            try:
                if not self._play(clip["path"], request, clip):
                    continue
                research = self.waiting_bank.research_clip()
                if research is None:
                    continue
                # A decisão de pesquisar pode chegar após o primeiro preset.
                # Texto final, cancelamento e shutdown encerram essa espera.
                while (not request.research_started.is_set() and not request.started
                       and not request.research_found.is_set()
                       and not request.cancelled.is_set() and not self.stopped.is_set()
                       and not request.ready.wait(.02)):
                    pass
                if (request.started or request.ready.is_set() or request.research_failed
                        or request.research_found.is_set()
                        or request.cancelled.is_set() or self.stopped.is_set()):
                    continue
                if request.ready.wait(.4):
                    continue
                if self._play(research["path"], request, research):
                    self._play_research_loop(request, stop_on_found=True)
            except Exception:
                # Preset é opcional. Falha aqui não cancela a resposta final.
                self._publish(request, "generating", message="Áudio de espera indisponível.")

    def _run_found(self):
        while not self.stopped.is_set():
            try:
                request, clip = self.found_jobs.get(timeout=0.1)
            except queue.Empty:
                continue
            played = False
            try:
                played = self._play(clip["path"], request, clip)
            except Exception:
                self._publish(request, "generating", message="Aviso de fonte indisponível.")
            finally:
                request.found_done.set()
            if played and not request.ready.is_set():
                try:
                    self._play_research_loop(request)
                except Exception:
                    self._publish(request, "generating", message="Som de pesquisa indisponível.")

    def _play_research_loop(self, request, stop_on_found=False):
        clip = self.waiting_bank.research_loop()
        if clip is None:
            return

        def finished():
            return (request.ready.is_set() or request.cancelled.is_set()
                    or self.stopped.is_set() or request.research_failed
                    or (stop_on_found and request.research_found.is_set()))

        if finished():
            return
        pcm = research_loop_pcm(clip)
        # Um WAV contínuo evita reabrir o player Windows a cada ciclo curto.
        # É temporário e cancelável, não aumenta o tempo de espera da resposta.
        with tempfile.TemporaryDirectory(prefix="research-loop-", dir=self._cache_dir()) as directory:
            path = Path(directory) / "typing.wav"
            remaining = 24000 * 2 * 120
            with wave.open(str(path), "wb") as writer:
                writer.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
                while remaining > 0:
                    chunk = pcm[:remaining]
                    writer.writeframesraw(chunk)
                    remaining -= len(chunk)
            with self.play_lock:
                if finished():
                    return
                with self.output_lock:
                    self.output_active.set()
                try:
                    while not finished():
                        player = self.player_factory(path, self.backend)
                        try:
                            self._publish(request, "waiting", message=clip["label"])
                            while not finished() and player.active:
                                request.ready.wait(.02)
                            if not finished():
                                error = player.completion_error()
                                if error:
                                    raise VoiceError("Falha no som de pesquisa.")
                        finally:
                            player.stop()
                finally:
                    self.muted_until = time.monotonic() + ECHO_TAIL_S
                    self.output_active.clear()
                    # Sob o lock: não deixa um evento tardio sobrescrever a voz.
                    self._publish(request, "generating")

    def _run(self):
        while not self.stopped.is_set():
            try:
                request, text = self.jobs.get(timeout=0.1)
            except queue.Empty:
                continue
            directory = None
            result = None
            try:
                audio = self.api.synthesize(text, request.cancelled)
                request.ready.set()
                if request.cancelled.is_set() or self.stopped.is_set():
                    continue
                directory = tempfile.TemporaryDirectory(prefix="tts-", dir=self._cache_dir())
                path = Path(directory.name) / "voice.wav"
                path.write_bytes(audio)
                while not request.found_done.wait(.02):
                    if request.cancelled.is_set() or self.stopped.is_set():
                        break
                if self._play(path, request):
                    result = dict(phase="done")
            except Cancelled:
                pass
            except PlaybackError as error:
                result = dict(phase="error", message="Voz gerada. " + str(error))
            except VoiceError as error:
                result = dict(phase="error", message=str(error))
            except Exception:
                result = dict(phase="error",
                              message="Não foi possível reproduzir a voz. Confira a saída de áudio e logs/worker.log.")
            finally:
                request.ready.set()
                try:
                    if directory is not None:
                        directory.cleanup()
                except Exception:
                    result = dict(phase="error", message="Não foi possível encerrar a saída de áudio.")
                if result:
                    self._publish(request, **result)

    @staticmethod
    def _cache_dir():
        path = Path(".runtime/tts").resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    def poll(self):
        while True:
            try:
                result = self.results.get_nowait()
            except queue.Empty:
                break
            if result["id"] == self.request_id and not self.stopped.is_set():
                if result["phase"] in ("done", "error") and self.request is not None:
                    self._reset_level(self.request)
                self.emit("voice", **result)
                if result["phase"] in ("done", "error"):
                    if result["phase"] == "error" and self.request is not None:
                        self.request.cancelled.set()
                    self.request_id = None
        with self.level_lock:
            level, self.latest_level = self.latest_level, None
        if level is not None and level["id"] == self.request_id and not self.stopped.is_set():
            self.emit("voice_level", **level)

    def close(self):
        with self.output_lock:
            self.stopped.set()
            wait_for_output = self.output_active.is_set()
        self.cancel()
        # Limite total inclui os três workers e a coleta do player nativo.
        deadline = time.monotonic() + (8 if wait_for_output else 0.2)
        for thread in (self.thread, self.waiting_thread, self.found_thread):
            thread.join(timeout=max(0, deadline - time.monotonic()))
