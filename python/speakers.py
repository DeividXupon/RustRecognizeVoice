"""Identidade do locutor no ElevenLabs, independente de STT, resposta e reprodução.

Só um ID explicitamente cadastrado pode ser conhecido. Rótulos anônimos da
diarização não são identidades, e falhas da API nunca significam desconhecido.
Áudio e transcrição auxiliar ficam apenas na memória durante a requisição.
"""

import io
import json
from pathlib import Path
import queue
import re
import threading
import wave

import requests

from tts import VoiceError, load_api_key, load_voice_config


TRANSCRIBE_URL = "https://api.elevenlabs.io/v1/speech-to-text"
MAX_PCM_BYTES = 16000 * 2 * 30
MAX_RESPONSE_BYTES = 2_000_000
ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,128}")
ANONYMOUS_ID = re.compile(r"speaker_[0-9]+")


class SpeakerError(Exception):
    """Erro público sanitizado: nunca inclui a resposta bruta ou a chave."""


class SpeakerCancelled(Exception):
    pass


def result(phase, speaker_id="", message=""):
    return {"phase": phase, "speaker_id": speaker_id, "message": message}


def load_speaker_config():
    try:
        config = json.loads(Path("config/speakers.json").read_text())
        if (not isinstance(config, dict)
                or type(config.get("enabled")) is not bool
                or not isinstance(config.get("speaker_ids"), list)
                or config.get("model", "scribe_v2") != "scribe_v2"
                or len(config["speaker_ids"]) > 1000):
            raise ValueError()
        for value in config["speaker_ids"]:
            if (not isinstance(value, str) or not ID_PATTERN.fullmatch(value)
                    or ANONYMOUS_ID.fullmatch(value)):
                raise ValueError()
        return config
    except (OSError, UnicodeError, ValueError, TypeError) as error:
        raise SpeakerError("Confira os IDs em config/speakers.json; não use rótulos speaker_0, speaker_1 etc.") from error


def _check_cancelled(cancelled):
    if cancelled is not None and cancelled.is_set():
        raise SpeakerCancelled()


def _http_error(status):
    return {
        400: "O ElevenLabs recusou a identificação do locutor.",
        401: "Confira a chave ElevenLabs e a permissão Speech to Text.",
        402: "Confira os créditos de Speech to Text no ElevenLabs.",
        403: "Confira a permissão Speech to Text e o acesso à Speaker Library.",
        404: "Identificação de locutor indisponível no ElevenLabs.",
        422: "O ElevenLabs recusou o áudio ou a configuração de identificação.",
        429: "Limite de identificação de locutores atingido no ElevenLabs.",
    }.get(status, "O serviço de identificação de locutores está indisponível.")


def _read_json(response, cancelled):
    body = bytearray()
    for chunk in response.iter_content(chunk_size=65536):
        _check_cancelled(cancelled)
        if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
            raise SpeakerError("Resposta de identificação acima do limite permitido.")
        body.extend(chunk)
    _check_cancelled(cancelled)
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError) as error:
        raise SpeakerError("Resposta de identificação inválida.") from error
    if not isinstance(payload, dict):
        raise SpeakerError("Resposta de identificação inválida.")
    return payload


def classify_speaker(payload, known_ids):
    """Exige uma única voz e correspondência exata com a biblioteca configurada."""
    words = payload.get("words")
    if not isinstance(words, list):
        raise SpeakerError("A identificação não retornou informações de locutor.")
    ids = set()
    has_words = False
    missing_id = False
    for word in words:
        if not isinstance(word, dict):
            raise SpeakerError("Resposta de identificação inválida.")
        if word.get("type") != "word":
            continue
        if not isinstance(word.get("text"), str):
            raise SpeakerError("Resposta de identificação inválida.")
        if not word["text"].strip():
            continue
        has_words = True
        speaker_id = word.get("speaker_id")
        if speaker_id is None or speaker_id == "":
            missing_id = True
        elif not isinstance(speaker_id, str) or not ID_PATTERN.fullmatch(speaker_id):
            raise SpeakerError("O serviço retornou um ID de locutor inválido.")
        else:
            ids.add(speaker_id)
    if not has_words:
        return result("idle", message="Sem fala suficiente para identificar.")
    if missing_id:
        raise SpeakerError("O serviço não atribuiu um ID à fala; identificação inconclusiva.")
    if len(ids) > 1:
        return result("error", message="Mais de um locutor; identificação inconclusiva.")
    if not ids:
        raise SpeakerError("O serviço não atribuiu um ID à fala; identificação inconclusiva.")
    speaker_id = next(iter(ids))
    # Mesmo cadastrado acidentalmente, speaker_N é indistinguível do ID anônimo.
    known = speaker_id in known_ids and not ANONYMOUS_ID.fullmatch(speaker_id)
    return result("known" if known else "unknown", speaker_id=speaker_id)


class SpeakerIdentifier:
    def __init__(self, config_loader=load_speaker_config):
        self.config_loader = config_loader

    def identify(self, pcm, cancelled=None):
        _check_cancelled(cancelled)
        try:
            config = self.config_loader()
            if not config["enabled"]:
                return result("idle", message="Identificação desativada.")
            if not isinstance(pcm, (bytes, bytearray)) or len(pcm) % 2 or len(pcm) > MAX_PCM_BYTES:
                raise SpeakerError("Áudio inválido para identificar o locutor.")
            if len(pcm) < 3200 or not any(pcm):
                return result("idle", message="Sem fala suficiente para identificar.")
            known_ids = set(config["speaker_ids"])
            if not known_ids:
                raise SpeakerError("Informe o Speaker ID cadastrado em config/speakers.json.")
            key = load_api_key(load_voice_config())
            _check_cancelled(cancelled)
            audio = io.BytesIO()
            with wave.open(audio, "wb") as writer:
                writer.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                writer.writeframes(pcm)
            with requests.post(
                TRANSCRIBE_URL, headers={"xi-api-key": key},
                files={"file": ("speaker.wav", audio.getvalue(), "audio/wav")},
                data={"model_id": "scribe_v2", "diarize": "true", "use_speaker_library": "true",
                      "language_code": "pt", "tag_audio_events": "false",
                      "timestamps_granularity": "word"},
                timeout=(5, 20), allow_redirects=False, stream=True,
            ) as response:
                _check_cancelled(cancelled)
                if response.status_code != 200:
                    raise SpeakerError(_http_error(response.status_code))
                payload = _read_json(response, cancelled)
            return classify_speaker(payload, known_ids)
        except SpeakerCancelled:
            raise
        except requests.Timeout:
            return result("error", message="O ElevenLabs demorou para identificar o locutor.")
        except requests.RequestException:
            return result("error", message="Sem conexão com a identificação de locutores ElevenLabs.")
        except (SpeakerError, VoiceError) as error:
            return result("error", message=str(error))


class SpeakerWorker:
    """Uma chamada em andamento e, no máximo, o último pedido aguardando."""

    def __init__(self, api, emit):
        self.api, self.emit = api, emit
        self.jobs = queue.Queue(maxsize=1)
        self.results = queue.Queue(maxsize=1)
        self.stopped = threading.Event()
        self.current = None
        self.generation = 0
        self.thread = threading.Thread(target=self._run, name="xupon-speaker", daemon=True)
        self.thread.start()

    @staticmethod
    def _replace(channel, value):
        while True:
            try:
                channel.put_nowait(value)
                return
            except queue.Full:
                try:
                    channel.get_nowait()
                except queue.Empty:
                    pass

    def start(self, request_id, pcm):
        if self.stopped.is_set():
            return
        self.cancel()
        cancelled = threading.Event()
        self.current = (self.generation, request_id, cancelled)
        self.emit("speaker", id=request_id, **result("identifying"))
        self._replace(self.jobs, (self.generation, request_id, cancelled, bytes(pcm)))

    def cancel(self):
        self.generation += 1
        if self.current is not None:
            self.current[2].set()
        self.current = None
        for channel in (self.jobs, self.results):
            while True:
                try:
                    channel.get_nowait()
                except queue.Empty:
                    break

    def _run(self):
        while not self.stopped.is_set():
            try:
                job = self.jobs.get(timeout=.1)
            except queue.Empty:
                continue
            if job is None:
                return
            generation, request_id, cancelled, pcm = job
            if cancelled.is_set():
                continue
            try:
                fields = self.api.identify(pcm, cancelled)
            except SpeakerCancelled:
                continue
            except Exception:
                fields = result("error", message="Não foi possível identificar o locutor.")
            if not self.stopped.is_set() and not cancelled.is_set():
                self._replace(self.results, (generation, request_id, fields))

    def poll(self):
        while True:
            try:
                generation, request_id, fields = self.results.get_nowait()
            except queue.Empty:
                break
            if (self.current is not None and generation == self.generation
                    and request_id == self.current[1] and not self.stopped.is_set()):
                self.emit("speaker", id=request_id, **fields)

    def close(self):
        self.stopped.set()
        self.cancel()
        self._replace(self.jobs, None)
        self.thread.join(timeout=.15)
