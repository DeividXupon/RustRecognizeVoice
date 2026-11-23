"""Scribe em tempo real; o encerramento da fala continua sendo decidido localmente."""

import asyncio
import base64
from contextlib import suppress
import json
import queue
import threading
from urllib.parse import urlencode

from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from tts import load_api_key, load_voice_config, validate_api_key


SAMPLE_RATE = 16_000
CHUNK_BYTES = 2_560
MIN_AUDIO_BYTES = SAMPLE_RATE * 2 * 2
URL = "wss://api.elevenlabs.io/v1/speech-to-text/realtime"
MODEL = "scribe_v3_live"


class SpeechError(RuntimeError):
    """Mensagem própria, segura para a interface; nunca contém resposta HTTP."""


def speech_error(kind):
    return {
        "auth_error": "Confira a chave ElevenLabs e a permissão Speech to Text.",
        "quota_exceeded": "Os créditos de transcrição ElevenLabs acabaram. Confira seu plano.",
        "unaccepted_terms": "Aceite os termos do Scribe no painel da ElevenLabs.",
        "rate_limited": "Limite de transcrições ElevenLabs atingido. Tente novamente em instantes.",
        "resource_exhausted": "A transcrição ElevenLabs está ocupada. Tente novamente.",
        "invalid_request": "A ElevenLabs recusou a configuração do Scribe em tempo real.",
        "input_error": "A ElevenLabs recusou o formato do áudio de entrada.",
        "chunk_size_exceeded": "O bloco de áudio excedeu o limite da ElevenLabs.",
        "queue_overflow": "A conexão ElevenLabs não acompanhou o áudio. Tente novamente.",
        "commit_throttled": "A ElevenLabs não conseguiu finalizar a transcrição. Tente novamente.",
        "insufficient_audio_activity": "A ElevenLabs encerrou a transcrição por falta de áudio.",
        "session_time_limit_exceeded": "A sessão de transcrição ElevenLabs atingiu seu limite.",
        "timeout": "A ElevenLabs demorou para transcrever. Tente novamente.",
        "invalid_response": "A ElevenLabs retornou uma transcrição inválida.",
    }.get(kind, "A conexão com a transcrição ElevenLabs foi interrompida. Tente novamente.")


class ElevenSpeech:
    provider = "ElevenLabs"
    # O primeiro parcial depende de pelo menos 2 s de áudio e do processamento.
    initial_text_timeout_s = 5.0

    def __init__(self, model=MODEL, smart_turn=False, api_key=None, ws_connect=None):
        if model not in ("scribe_v3_live", "scribe_v2_realtime"):
            raise SpeechError("Modelo de transcrição ElevenLabs inválido.")
        self.model = model
        self.smart_turn = smart_turn
        self._key = (load_api_key(load_voice_config()) if api_key is None
                     else validate_api_key(api_key))
        self.ws_connect = ws_connect or connect
        self._lock = threading.Lock()
        self._streams = set()
        self._closed = False

    def open_stream(self, callback):
        with self._lock:
            if self._closed:
                raise SpeechError("O cliente de transcrição foi encerrado.")
            stream = ElevenSpeechStream(self, callback)
            self._streams.add(stream)
            stream.thread.start()
        return stream

    def _released(self, stream):
        with self._lock:
            self._streams.discard(stream)

    def close(self):
        with self._lock:
            self._closed = True
            streams = tuple(self._streams)
        for stream in streams:
            stream.cancel()


class ElevenSpeechStream:
    """Fila limitada na captura; WebSocket e finalização em uma thread separada."""

    def __init__(self, api, callback):
        self.api, self.callback = api, callback
        self.audio = queue.Queue(maxsize=50)  # Quatro segundos, sem descartar fonemas.
        self.finishing = threading.Event()
        self.cancelled = threading.Event()
        self.finished = threading.Event()
        self.loop = self.task = None
        self.thread = threading.Thread(target=self._run, name="eleven-speech", daemon=True)

    def send(self, pcm):
        if self.finishing.is_set() or self.cancelled.is_set() or self.finished.is_set():
            return
        if len(pcm) % 2:
            raise SpeechError("O comando precisa conter PCM de 16 bits.")
        for offset in range(0, len(pcm), CHUNK_BYTES):
            try:
                self.audio.put_nowait(bytes(pcm[offset:offset + CHUNK_BYTES]))
            except queue.Full:
                self.cancel()
                raise SpeechError("A conexão ElevenLabs não acompanhou o áudio. Tente novamente.") from None

    def finish(self):
        self.finishing.set()

    def cancel(self):
        self.cancelled.set()
        self.finishing.set()
        if self.loop is not None and self.task is not None:
            with suppress(RuntimeError):
                self.loop.call_soon_threadsafe(self.task.cancel)

    def _emit(self, result):
        if not self.cancelled.is_set():
            self.callback(result)

    def _run(self):
        try:
            asyncio.run(self._session())
        except asyncio.CancelledError:
            pass
        except InvalidStatus as error:
            status = error.response.status_code
            kind = {401: "auth_error", 403: "auth_error", 402: "quota_exceeded",
                    429: "rate_limited", 400: "invalid_request", 422: "invalid_request"}.get(status)
            self._emit({"kind": "error", "message": speech_error(kind)})
        except SpeechError as error:
            self._emit({"kind": "error", "message": str(error)})
        except TimeoutError:
            self._emit({"kind": "error", "message": speech_error("timeout")})
        except Exception:
            # Nenhum detalhe remoto, header ou credencial passa para a TUI/logs.
            self._emit({"kind": "error", "message": speech_error(None)})
        finally:
            self.finished.set()
            self.api._released(self)

    @staticmethod
    def _parse(raw):
        try:
            message = json.loads(raw)
        except (ValueError, TypeError, UnicodeError):
            raise SpeechError(speech_error("invalid_response")) from None
        if not isinstance(message, dict) or not isinstance(message.get("message_type"), str):
            raise SpeechError(speech_error("invalid_response"))
        return message

    @staticmethod
    def _raise_error(message):
        kind = message["message_type"]
        if kind in {"error", "auth_error", "quota_exceeded", "transcriber_error", "input_error",
                    "invalid_request", "commit_throttled", "unaccepted_terms", "rate_limited",
                    "queue_overflow", "resource_exhausted", "session_time_limit_exceeded",
                    "chunk_size_exceeded", "insufficient_audio_activity"}:
            raise SpeechError(speech_error(kind))

    async def _session(self):
        self.loop = asyncio.get_running_loop()
        self.task = asyncio.current_task()
        if self.cancelled.is_set():
            return
        url = URL + "?" + urlencode({"model_id": self.api.model, "audio_format": "pcm_16000",
                                     "language_code": "pt", "commit_strategy": "manual"})
        socket = await self.api.ws_connect(
            url, additional_headers={"xi-api-key": self.api._key}, open_timeout=5,
            close_timeout=1, max_queue=16, max_size=1_000_000,
        )
        sender = receiver = None
        commit_sent = asyncio.Event()
        try:
            # Não anunciamos streaming só porque o handshake HTTP abriu.
            async with asyncio.timeout(5):
                while True:
                    message = self._parse(await socket.recv())
                    self._raise_error(message)
                    if message["message_type"] == "session_started":
                        break
                    if message["message_type"] != "warning":
                        raise SpeechError(speech_error("invalid_response"))
            self._emit({"kind": "streaming"})
            sender = asyncio.create_task(self._send_audio(socket, commit_sent))
            receiver = asyncio.create_task(self._receive_text(socket, commit_sent))
            # Erros de envio não ficam escondidos enquanto o receptor espera texto.
            done, _ = await asyncio.wait((sender, receiver), return_when=asyncio.FIRST_COMPLETED)
            if sender in done:
                await sender
                async with asyncio.timeout(10):
                    await receiver
            else:
                await receiver
        finally:
            for task in (sender, receiver):
                if task is not None:
                    task.cancel()
            await asyncio.gather(*(task for task in (sender, receiver) if task is not None),
                                 return_exceptions=True)
            with suppress(Exception, asyncio.CancelledError):
                async with asyncio.timeout(1):
                    await socket.close()

    async def _chunk(self, socket, pcm, commit=False):
        async with asyncio.timeout(5):
            await socket.send(json.dumps({"message_type": "input_audio_chunk",
                                          "audio_base_64": base64.b64encode(pcm).decode("ascii"),
                                          "sample_rate": SAMPLE_RATE, "commit": commit}))

    async def _send_audio(self, socket, commit_sent):
        sent_bytes = 0
        while not self.cancelled.is_set():
            try:
                pcm = self.audio.get_nowait()
            except queue.Empty:
                if self.finishing.is_set():
                    # O Scribe começa a processar após 2 s de áudio. Só após o
                    # endpoint local, completa comandos curtos com silêncio;
                    # nunca mantém o microfone aberto para atingir esse mínimo.
                    if sent_bytes < MIN_AUDIO_BYTES:
                        for offset in range(sent_bytes, MIN_AUDIO_BYTES, CHUNK_BYTES):
                            await self._chunk(socket, bytes(min(CHUNK_BYTES, MIN_AUDIO_BYTES - offset)))
                            await asyncio.sleep(0)
                    commit_sent.set()
                    await self._chunk(socket, b"", commit=True)
                    return
                await asyncio.sleep(0.01)
                continue
            await self._chunk(socket, pcm)
            sent_bytes += len(pcm)
            await asyncio.sleep(0)

    async def _receive_text(self, socket, commit_sent):
        final = []
        while True:
            message = self._parse(await socket.recv())
            self._raise_error(message)
            kind = message["message_type"]
            if kind not in ("partial_transcript", "committed_transcript"):
                # Com timestamps ativados, há um segundo evento do mesmo trecho.
                # Aqui consumimos apenas o committed simples, sem duplicar texto.
                continue
            text = message.get("text")
            if not isinstance(text, str):
                raise SpeechError(speech_error("invalid_response"))
            text = text.strip()
            if kind == "committed_transcript":
                if text:
                    final.append(text)
                if commit_sent.is_set():
                    self._emit({"kind": "done", "text": " ".join(final)})
                    return
                self._emit({"kind": "partial", "text": " ".join(final)})
            else:
                self._emit({"kind": "partial", "text": " ".join(final + [text]).strip()})
