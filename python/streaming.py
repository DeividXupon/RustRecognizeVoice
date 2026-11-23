"""Provedores incrementais: Gemini SSE e ElevenLabs TTD/PCM, canceláveis por tarefa."""

import asyncio
import base64
import binascii
import codecs
from contextlib import aclosing, suppress
import json
import re
import sys
from urllib.parse import urlencode

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

from answers import AnswerError, MODEL, SYSTEM_INSTRUCTION, http_error
from cloud_auth import CloudAuthError, get_google_auth
from reactions import REACTION_INSTRUCTION
from transcription import resolve_project
from tts import VoiceError, elevenlabs_error, load_api_key, load_voice_config

TTD_URL = "wss://api.elevenlabs.io/v1/text-to-dialogue/stream-input"
TTS_STREAM_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}/stream"
MAX_STREAM_BYTES = 12_000_000
MAX_TEXT_CHARS = 5000


async def sse_data(chunks):
    """SSE com UTF-8/CRLF fragmentados, comentários e eventos com várias linhas."""
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    pending = ""
    fields = []
    total = 0

    def line_data(line):
        if line.startswith("data:"):
            fields.append(line[5:].removeprefix(" "))

    async for chunk in chunks:
        total += len(chunk)
        if total > 2_000_000:
            raise AnswerError("A resposta do Gemini ultrapassou o limite permitido.")
        pending += decoder.decode(chunk)
        while "\n" in pending:
            line, pending = pending.split("\n", 1)
            line = line.removesuffix("\r")
            if not line:
                if fields:
                    yield "\n".join(fields)
                    fields.clear()
            else:
                line_data(line)
        if len(pending) > 262144 or sum(map(len, fields)) > 262144:
            raise AnswerError("O Gemini retornou um evento de streaming inválido.")
    pending += decoder.decode(b"", final=True)
    if pending:
        line_data(pending.removesuffix("\r"))
    if fields:
        yield "\n".join(fields)


class GoogleStreamingAnswers:
    supports_response_intent = True
    supports_people_context = True

    def __init__(self, project=None, voice_enabled=True, auth=None, client=None,
                 research=None, owns_research=True, play_tv=None, weather=None, calendar=None, people=None):
        self.project = resolve_project(project)
        self.auth = auth or get_google_auth()
        self.client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(25, connect=5, pool=5), follow_redirects=False,
            limits=httpx.Limits(max_connections=2, max_keepalive_connections=2),
        )
        self._owns_client = client is None
        self.research = research
        self.play_tv = play_tv
        from weather import OpenMeteo
        self.weather = weather if weather is not None else OpenMeteo()
        from calendar_service import CalendarService
        self.calendar = calendar if calendar is not None else CalendarService()
        from people_workflow import PeopleWorkflow
        self.people = PeopleWorkflow() if people is None else people
        self._owns_research = owns_research
        self.instruction = SYSTEM_INSTRUCTION + (REACTION_INSTRUCTION if voice_enabled else "")
        self.url = (f"https://aiplatform.googleapis.com/v1/projects/{self.project}/locations/global/"
                    f"publishers/google/models/{MODEL}:streamGenerateContent?alt=sse")
        self.last_usage = {}
        self.last_finish_reason = ""

    async def stream(self, text, history=(), conversation_id=None, clarify=False, on_intent=None, speaker=None):
        self.last_usage = {}
        self.last_finish_reason = ""
        if not isinstance(text, str) or not text.strip():
            raise AnswerError("O pedido está vazio.")
        from conversation_memory import requests_new_conversation
        if requests_new_conversation(text):
            history = ()
            reset = getattr(self.research, "reset_conversation", None)
            if conversation_id and callable(reset):
                from opencode_research import ResearchError
                try:
                    await reset(conversation_id)
                except ResearchError as error:
                    yield dict(event="notice", message=str(error), error=True)
        contents = []
        for turn in history:
            if not isinstance(turn, dict) or turn.get("role") not in ("user", "model") or not isinstance(turn.get("text"), str):
                raise AnswerError("O histórico da conversa é inválido.")
            if turn["text"].strip():
                contents.append({"role": turn["role"], "parts": [{"text": turn["text"]}]})
        contents.append({"role": "user", "parts": [{"text": text}]})
        payload = {
            "systemInstruction": {"parts": [{"text": self.instruction}]},
            "contents": contents,
            "generationConfig": {"responseModalities": ["TEXT"], "candidateCount": 1,
                                 "maxOutputTokens": 512, "thinkingConfig": {"thinkingLevel": "MINIMAL"}},
        }
        if clarify:
            if on_intent:
                on_intent("clarify")
            payload["systemInstruction"]["parts"].append({"text": (
                "Neste turno o usuário fez uma pausa prolongada ao formular o pedido. "
                "Ajude-o a continuar com UMA pergunta curta, natural e específica ao trecho ouvido, "
                "idealmente até 12 palavras. "
                "Não invente a parte que falta, não dê sermão nem comente a pausa. "
                "Sem apresentação, piada, ameaça, ferramentas ou explicação. "
                "Se o texto final já for uma pergunta completa, responda brevemente com o que sabe; "
                "não invente dados atuais. Preserve o estilo de voz, com tom atento e paciente."
            )})
            payload["generationConfig"]["maxOutputTokens"] = 96
        from research_routing import stream_with_research
        from people import PeopleError
        try:
            people_turn = await self.people.turn(conversation_id, speaker, text, history) if self.people else None
            if people_turn:
                payload['systemInstruction']['parts'].append({'text': people_turn.instruction()})
            async with aclosing(stream_with_research(self, payload, conversation_id=conversation_id,
                                                     on_intent=on_intent, allow_external=not clarify,
                                                     people=people_turn)) as stream:
                async for item in stream:
                    yield item
        except PeopleError as error:
            raise AnswerError(str(error)) from error

    async def _parts(self, payload):
        self.last_finish_reason = ""
        try:
            token = await self.auth.token()
            async with asyncio.timeout(45):
                async with self.client.stream("POST", self.url, json=payload, headers={
                    "Authorization": f"Bearer {token}", "X-Goog-User-Project": self.project,
                    "Accept": "text/event-stream",
                }) as response:
                    if response.status_code != 200:
                        raise AnswerError(http_error(response.status_code))
                    async for event in sse_data(response.aiter_bytes()):
                        if event == "[DONE]":
                            break
                        data = json.loads(event)
                        if not isinstance(data, dict) or data.get("error"):
                            raise AnswerError("O Gemini interrompeu a resposta.")
                        if data.get("promptFeedback", {}).get("blockReason"):
                            raise AnswerError("O Gemini não pôde responder a este pedido.")
                        usage = data.get("usageMetadata")
                        if isinstance(usage, dict):
                            self.last_usage = {k: v for k, v in usage.items() if k.endswith("TokenCount") and type(v) is int}
                        candidates = data.get("candidates") or []
                        if not candidates:
                            continue
                        candidate = candidates[0]
                        reason = candidate.get("finishReason")
                        if reason:
                            self.last_finish_reason = reason
                            if reason not in ("STOP", "MAX_TOKENS"):
                                raise AnswerError("O Gemini não pôde concluir a resposta. Tente reformular o pedido.")
                        for part in candidate.get("content", {}).get("parts", []):
                            if not isinstance(part, dict):
                                raise AnswerError("O Gemini retornou um trecho inválido.")
                            yield part
            if not self.last_finish_reason:
                raise AnswerError("A conexão com o Gemini terminou antes de concluir a resposta.")
        except CloudAuthError as error:
            raise AnswerError(str(error)) from None
        except (TimeoutError, httpx.TimeoutException):
            raise AnswerError("O Gemini demorou para responder. Tente outra ativação.") from None
        except httpx.HTTPError:
            raise AnswerError("Sem conexão com o Gemini. Tente outra ativação.") from None
        except (ValueError, UnicodeError, KeyError, TypeError, AttributeError):
            raise AnswerError("O Gemini retornou um streaming inválido.") from None

    async def aclose(self):
        try:
            if self._owns_client:
                await self.client.aclose()
        finally:
            if self.research is not None and self._owns_research:
                await self.research.aclose()
            if self.play_tv is not None and self._owns_research:
                await self.play_tv.aclose()


class _UnsupportedDialogue(Exception):
    pass


class _ReplayText:
    """Um leitor do LLM; fallback pode reler só os deltas já recebidos."""

    def __init__(self, source):
        self.source = source
        self.chunks = []
        self.changed = asyncio.Condition()
        self.done = False
        self.error = None
        self.size = 0

    async def produce(self):
        try:
            async for text in self.source:
                if not isinstance(text, str):
                    raise VoiceError("O texto incremental da voz é inválido.")
                if not text:
                    continue
                self.size += len(text)
                if self.size > MAX_TEXT_CHARS:
                    raise VoiceError("A resposta ultrapassou o limite de voz com as reações.")
                async with self.changed:
                    self.chunks.append(text)
                    self.changed.notify_all()
        except Exception as error:
            self.error = error if isinstance(error, VoiceError) else VoiceError("A geração do texto foi interrompida.")
        finally:
            if hasattr(self.source, "aclose"):
                with suppress(Exception):
                    await self.source.aclose()
            async with self.changed:
                self.done = True
                self.changed.notify_all()

    async def iterate(self):
        index = 0
        while True:
            async with self.changed:
                await self.changed.wait_for(lambda: index < len(self.chunks) or self.done)
                if index < len(self.chunks):
                    text = self.chunks[index]
                    index += 1
                else:
                    if self.error:
                        raise self.error
                    return
            yield text


def _has_words(text):
    return bool(re.sub(r"\[[^\]]*\]", "", text).strip())


def _word_boundary(text):
    inside_tag = False
    boundary = -1
    for index, char in enumerate(text):
        if char == "[":
            inside_tag = True
        elif char == "]":
            inside_tag = False
        elif char.isspace() and not inside_tag:
            boundary = index
    return boundary


class ElevenStreamingVoice:
    def __init__(self, client=None, ws_connect=None, allow_http_fallback=True):
        self.client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(40, connect=5, pool=5), follow_redirects=False,
            limits=httpx.Limits(max_connections=2, max_keepalive_connections=2),
        )
        self._owns_client = client is None
        self.ws_connect = ws_connect or connect
        self.allow_http_fallback = allow_http_fallback
        self.transport_used = ""
        self.fallback_reason = ""
        self.last_characters = 0

    async def stream(self, text_iterator):
        # O provedor gera mais rápido do que o headset reproduz. Se recv()
        # aguardasse a fila do player, max_queue pausaria até a leitura de pong
        # e uma conexão saudável cairia por timeout em respostas longas.
        # Guarda no máximo MAX_STREAM_BYTES (12 MB / 250 s de PCM), sem criar
        # uma fila de objetos por pacote. Só o player mantém a fila curta.
        audio = bytearray()
        changed = asyncio.Condition()
        finished = False
        failure = None

        async def receive():
            nonlocal finished, failure
            try:
                async with aclosing(self._receive_audio(text_iterator)) as source:
                    async for chunk in source:
                        if len(audio) + len(chunk) > MAX_STREAM_BYTES:
                            raise VoiceError("O áudio do ElevenLabs ultrapassou o limite permitido.")
                        async with changed:
                            audio.extend(chunk)
                            changed.notify_all()
            except Exception as error:
                failure = error
            finally:
                async with changed:
                    finished = True
                    changed.notify_all()

        reader = asyncio.create_task(receive())
        offset = 0
        try:
            while True:
                async with changed:
                    await changed.wait_for(lambda: offset < len(audio) or finished)
                    if offset < len(audio):
                        end = min(offset + 4800, len(audio))
                        chunk = bytes(audio[offset:end])
                        offset = end
                    elif failure is not None:
                        raise failure
                    else:
                        return
                yield chunk
        finally:
            reader.cancel()
            with suppress(asyncio.CancelledError):
                await reader
            audio.clear()

    async def _receive_audio(self, text_iterator):
        config = load_voice_config()
        key = load_api_key(config)
        replay = _ReplayText(text_iterator)
        producer = asyncio.create_task(replay.produce())
        emitted = False
        total = 0
        self.transport_used = "websocket"
        self.fallback_reason = ""
        self.last_characters = 0
        try:
            try:
                async with aclosing(self._websocket(replay, config, key)) as stream:
                    async for audio in stream:
                        total += len(audio)
                        if total > MAX_STREAM_BYTES:
                            raise VoiceError("O áudio do ElevenLabs ultrapassou o limite permitido.")
                        emitted = True
                        yield audio
            except _UnsupportedDialogue as error:
                if emitted or not self.allow_http_fallback:
                    raise VoiceError("O streaming de diálogo ElevenLabs não está disponível para esta conta/modelo.") from None
                self.transport_used = "http"
                self.fallback_reason = str(error) or "Diálogo incremental indisponível; usando streaming HTTP por frases."
                async with aclosing(self._http_sentences(replay, config, key)) as stream:
                    async for audio in stream:
                        total += len(audio)
                        if total > MAX_STREAM_BYTES:
                            raise VoiceError("O áudio do ElevenLabs ultrapassou o limite permitido.")
                        emitted = True
                        yield audio
            if not emitted:
                raise VoiceError("O ElevenLabs não retornou áudio para esta resposta.")
        except (TimeoutError, httpx.TimeoutException):
            raise VoiceError("O ElevenLabs demorou para gerar a voz.") from None
        except (ConnectionClosed, WebSocketException, OSError, httpx.HTTPError) as error:
            # Não registra motivos/corpos do provedor, texto ou credenciais.
            received = getattr(getattr(error, "rcvd", None), "code", None)
            sent = getattr(getattr(error, "sent", None), "code", None)
            print(f"TTS transport interrupted: type={type(error).__name__} "
                  f"received_code={received} sent_code={sent} audio_bytes={total}",
                  file=sys.stderr, flush=True)
            raise VoiceError("A conexão de voz foi interrompida. A resposta em texto continua disponível.") from None
        except (ValueError, TypeError, KeyError, AttributeError, binascii.Error):
            raise VoiceError("O ElevenLabs retornou um streaming de áudio inválido.") from None
        finally:
            self.last_characters = replay.size
            producer.cancel()
            with suppress(asyncio.CancelledError):
                await producer

    async def _websocket(self, replay, config, key):
        url = TTD_URL + "?" + urlencode({"model_id": config["model"], "language_code": config["language_code"],
                                       "output_format": "pcm_24000"})
        try:
            socket = await self.ws_connect(url, additional_headers={"xi-api-key": key},
                                           open_timeout=5, close_timeout=1, max_queue=8, max_size=2_000_000)
        except InvalidStatus as error:
            if error.response.status_code in (400, 403, 404, 405, 426):
                raise _UnsupportedDialogue() from None
            raise VoiceError(elevenlabs_error(error.response.status_code)) from None
        send_task = keepalive = receiver = None
        total_audio = 0
        odd_byte = b""
        try:
            await socket.send(json.dumps({"voices": [config["voice_id"]],
                                          "voice_settings": {"stability": config["stability"]}}))

            async def send_text():
                pending = ""
                prefix = f"[{config['base_direction']}] "
                async for text in replay.iterate():
                    pending += text
                    # Deltas não são necessariamente palavras; enviar unidades completas.
                    boundary = _word_boundary(pending)
                    if boundary >= 0:
                        chunk, pending = pending[:boundary + 1], pending[boundary + 1:]
                        if _has_words(chunk):
                            await socket.send(json.dumps({"inputs": [{"text": prefix + chunk,
                                                                     "voice_id": config["voice_id"],
                                                                     "new_turn": False}]}))
                            prefix = ""
                        else:
                            prefix += chunk
                if pending.strip():
                    await socket.send(json.dumps({"inputs": [{"text": prefix + pending,
                                                             "voice_id": config["voice_id"],
                                                             "new_turn": False}]}))
                # Fim normal apenas. CancelledError nunca passa por este flush.
                await socket.send(json.dumps({"close_socket": True}))

            async def keep_alive():
                while True:
                    await asyncio.sleep(8)
                    await socket.send(json.dumps({"keep_alive": True}))

            send_task = asyncio.create_task(send_text())
            keepalive = asyncio.create_task(keep_alive())
            while True:
                if send_task.done():
                    await send_task
                receiver = asyncio.create_task(socket.recv())
                watch = [receiver] + ([send_task] if not send_task.done() else [])
                done, _ = await asyncio.wait(watch, timeout=40, return_when=asyncio.FIRST_COMPLETED)
                if not done:
                    raise TimeoutError()
                if send_task.done():
                    await send_task
                if not receiver.done():
                    message = await asyncio.wait_for(receiver, timeout=40)
                else:
                    message = receiver.result()
                data = json.loads(message)
                if data.get("error") or data.get("message") and data.get("code"):
                    detail = data.get("error")
                    code = str(detail.get("code", detail.get("status", ""))) if isinstance(detail, dict) else str(detail or data.get("code", ""))
                    if not total_audio and code == "input_text_empty" and _has_words("".join(replay.chunks)):
                        # TTD v4 pode recusar respostas numéricas curtas como "5.".
                        # HTTP aceita esse conteúdo; nunca repete áudio já entregue.
                        raise _UnsupportedDialogue("O diálogo recusou a resposta curta; usando a mesma voz por HTTP.")
                    if not total_audio and code in ("unsupported_model", "model_not_supported", "unsupported_endpoint", "feature_not_available", "feature_not_enabled"):
                        raise _UnsupportedDialogue()
                    raise VoiceError("O ElevenLabs recusou o streaming de voz. Confira a conta e o modelo.")
                if data.get("audio"):
                    audio = odd_byte + base64.b64decode(data["audio"], validate=True)
                    odd_byte = audio[-1:] if len(audio) % 2 else b""
                    audio = audio[:len(audio) - len(odd_byte)]
                    total_audio += len(audio)
                    if audio:
                        yield audio
                if data.get("is_final"):
                    if odd_byte:
                        raise VoiceError("O streaming PCM terminou com uma amostra incompleta.")
                    await send_task
                    return
        finally:
            for task in (send_task, keepalive, receiver):
                if task:
                    task.cancel()
            for task in (send_task, keepalive, receiver):
                if task:
                    with suppress(asyncio.CancelledError, Exception):
                        await task
            # Fechar o transporte interrompe a geração; não envia close_socket/flush.
            with suppress(Exception):
                await socket.close()

    async def _http_sentences(self, replay, config, key):
        pending = ""
        previous_ids = []

        async def sentences():
            nonlocal pending
            async for text in replay.iterate():
                pending += text
                while True:
                    # Evita cortar tags ou separadores decimais sem espaço.
                    match = re.search(r"[.!?](?=\s)(?![^\[]*\])", pending)
                    if not match or not _has_words(pending[:match.end()]):
                        break
                    sentence, pending = pending[:match.end()], pending[match.end():]
                    yield sentence
            if _has_words(pending):
                yield pending

        async for sentence in sentences():
            payload = {"text": f"[{config['base_direction']}] {sentence}", "model_id": config["model"],
                       "language_code": config["language_code"], "voice_settings": {"stability": config["stability"]}}
            if previous_ids and config["model"] == "eleven_v4":
                payload["previous_request_ids"] = previous_ids[-3:]
            async with self.client.stream("POST", TTS_STREAM_URL.format(voice_id=config["voice_id"]),
                                          params={"output_format": "pcm_24000"}, json=payload,
                                          headers={"xi-api-key": key, "Accept": "application/octet-stream"}) as response:
                if response.status_code != 200:
                    raise VoiceError(elevenlabs_error(response.status_code))
                odd_byte = b""
                received = False
                async for chunk in response.aiter_bytes():
                    audio = odd_byte + chunk
                    odd_byte = audio[-1:] if len(audio) % 2 else b""
                    audio = audio[:len(audio) - len(odd_byte)]
                    if audio:
                        received = True
                        yield audio
                if odd_byte or not received:
                    raise VoiceError("O ElevenLabs retornou um streaming PCM incompleto.")
                request_id = response.headers.get("request-id")
                if request_id:
                    previous_ids.append(request_id)

    async def aclose(self):
        if self._owns_client:
            await self.client.aclose()
