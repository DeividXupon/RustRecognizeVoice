"""Stream dialogue audio from ElevenLabs and fall back before playback has committed."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import re
import sys
from collections.abc import AsyncGenerator, AsyncIterable
from contextlib import aclosing, suppress
from urllib.parse import urlencode

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

from xupon.adapters.auth.elevenlabs.credentials import load_api_key
from xupon.adapters.tts.elevenlabs.voice import VoiceConfig, elevenlabs_error, load_voice_config
from xupon.bootstrap.regional import message as localized
from xupon.voice_interaction.speech_output.ports import VoiceError
from xupon.voice_interaction.speech_output.reactions import ExpressionTrack

TTD_URL = "wss://api.elevenlabs.io/v1/text-to-dialogue/stream-input"
TTS_STREAM_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}/stream"
MAX_STREAM_BYTES = 12_000_000
MAX_TEXT_CHARS = 5000


class _UnsupportedDialogue(Exception):
    """Signals that incremental dialogue is unavailable before audible output starts."""
    pass


class _ReplayText:
    """Buffer a single upstream text stream so the HTTP fallback can replay its prefix."""

    def __init__(self, source: AsyncIterable[str]) -> None:
        """Attach the upstream deltas and initialize the shared replay cursor state."""
        self.source = source
        self.chunks: list[str] = []
        self.changed = asyncio.Condition()
        self.done = False
        self.error: VoiceError | None = None
        self.size = 0

    async def produce(self) -> None:
        """Consume upstream text once, notifying readers on each delta and on completion or failure."""
        try:
            async for text in self.source:
                if not isinstance(text, str):
                    raise VoiceError(localized("streaming.invalid_text_fragment_for_speech_synthesis"))
                if not text:
                    continue
                self.size += len(text)
                if self.size > MAX_TEXT_CHARS:
                    raise VoiceError(localized("streaming.the_reply_and_its_performance_tags"))
                async with self.changed:
                    self.chunks.append(text)
                    self.changed.notify_all()
        except Exception as error:
            self.error = error if isinstance(error, VoiceError) else VoiceError(localized("streaming.text_generation_was_interrupted"))
        finally:
            if hasattr(self.source, "aclose"):
                with suppress(Exception):
                    await self.source.aclose()
            async with self.changed:
                self.done = True
                self.changed.notify_all()

    async def iterate(self) -> AsyncGenerator[str, None]:
        """Replay from the first delta, then wait for newly produced text or raise the producer failure."""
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


def _has_words(text: str) -> bool:
    """Check for spoken content after stripping bracketed performance cues."""
    return bool(re.sub(r"\[[^\]]*\]", "", text).strip())


def _word_boundary(text: str) -> int:
    """Locate a safe split that preserves incomplete words and bracketed directions."""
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


from xupon.adapters.tts.elevenlabs.voice import waiting_bank


class ElevenStreamingVoice:
    """Stream bounded PCM over dialogue WebSocket with an HTTP sentence fallback."""
    waiting_bank = staticmethod(waiting_bank)

    def __init__(self, client: httpx.AsyncClient | None = None, ws_connect: type[connect] | None = None,
                 allow_http_fallback: bool = True) -> None:
        """Track HTTP ownership so injected clients can outlive this synthesizer."""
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

    async def fixed_prompt(self, text: str) -> AsyncGenerator[bytes, None]:
        """Yield the PCM payload of a cached or newly rendered registration WAV."""
        import io
        import threading
        import wave

        from xupon.adapters.tts.elevenlabs.voice import ElevenLabsVoice

        cancelled = threading.Event()
        try:
            wav = await asyncio.to_thread(ElevenLabsVoice().synthesize, text, cancelled)
            with wave.open(io.BytesIO(wav)) as reader:
                while chunk := reader.readframes(2400):
                    yield chunk
        finally:
            cancelled.set()

    supports_expression_alignment = True

    async def stream(self, text_iterator: AsyncIterable[str], *,
                     expressions: ExpressionTrack | None = None) -> AsyncGenerator[bytes, None]:
        """Buffer provider output independently of player speed and propagate reader failures after queued audio."""
        # The provider can outrun the headset. Drain the socket so backpressure from playback
        # cannot block WebSocket pongs. MAX_STREAM_BYTES bounds the PCM backlog to 12 MB (250
        # seconds) without allocating a queue entry per packet.
        audio = bytearray()
        changed = asyncio.Condition()
        finished = False
        failure: Exception | None = None

        async def receive() -> None:
            """Read ahead within the audio byte limit and wake the consumer even after failure."""
            nonlocal finished, failure
            try:
                async with aclosing(self._receive_audio(text_iterator, expressions)) as source:
                    async for chunk in source:
                        if len(audio) + len(chunk) > MAX_STREAM_BYTES:
                            raise VoiceError(localized("streaming.elevenlabs_audio_exceeded_the_size_limit"))
                        async with changed:
                            audio.extend(chunk)
                            changed.notify_all()
                if expressions is not None:
                    expressions.duration = len(audio) / 48000.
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

    async def _receive_audio(
        self, text_iterator: AsyncIterable[str], expressions: ExpressionTrack | None,
    ) -> AsyncGenerator[bytes, None]:
        """Choose dialogue or HTTP and replay the same text only while fallback remains possible."""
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
                async with aclosing(self._websocket(replay, config, key, expressions)) as stream:
                    async for audio in stream:
                        total += len(audio)
                        if total > MAX_STREAM_BYTES:
                            raise VoiceError(localized("streaming.elevenlabs_audio_exceeded_the_size_limit"))
                        emitted = True
                        yield audio
            except _UnsupportedDialogue as error:
                if emitted or not self.allow_http_fallback:
                    raise VoiceError(localized("streaming.elevenlabs_dialogue_streaming_is_unavailable_for")) from None
                self.transport_used = "http"
                self.fallback_reason = str(error) or localized("streaming.incremental_dialogue_is_unavailable_using_http")
                async with aclosing(self._http_sentences(replay, config, key)) as stream:
                    async for audio in stream:
                        total += len(audio)
                        if total > MAX_STREAM_BYTES:
                            raise VoiceError(localized("streaming.elevenlabs_audio_exceeded_the_size_limit"))
                        emitted = True
                        yield audio
            if not emitted:
                raise VoiceError(localized("streaming.elevenlabs_returned_no_audio_for_this"))
        except (TimeoutError, httpx.TimeoutException):
            raise VoiceError(localized("streaming.elevenlabs_timed_out_while_generating_speech")) from None
        except (ConnectionClosed, WebSocketException, OSError, httpx.HTTPError) as error:
            # Keep provider response bodies, reasons, speech text and credentials out of logs.
            received = getattr(getattr(error, "rcvd", None), "code", None)
            sent = getattr(getattr(error, "sent", None), "code", None)
            print(f"TTS transport interrupted: type={type(error).__name__} "
                  f"received_code={received} sent_code={sent} audio_bytes={total}",
                  file=sys.stderr, flush=True)
            raise VoiceError(localized("streaming.the_speech_connection_was_interrupted_the")) from None
        except (ValueError, TypeError, KeyError, AttributeError, binascii.Error):
            raise VoiceError(localized("streaming.elevenlabs_returned_an_invalid_audio_stream")) from None
        finally:
            self.last_characters = replay.size
            producer.cancel()
            with suppress(asyncio.CancelledError):
                await producer

    async def _websocket(
        self, replay: _ReplayText, config: VoiceConfig, key: str, expressions: ExpressionTrack | None,
    ) -> AsyncGenerator[bytes, None]:
        """Stream text and aligned PCM concurrently and stop both helper tasks when the socket closes."""
        url = TTD_URL + "?" + urlencode({"model_id": config["model"], "language_code": config["language_code"],
                                       "output_format": "pcm_24000",
                                       **({"sync_alignment": "true"} if expressions is not None else {})})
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

            async def send_text() -> None:
                """Send complete words as they arrive, flushing the final fragment on normal completion."""
                pending = ""
                prefix = f"[{config['base_direction']}] "
                async for text in replay.iterate():
                    pending += text
                    # A delta can split a word. Send complete units to the synthesizer.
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
                # Flush only after normal completion. Cancellation discards the remainder.
                await socket.send(json.dumps({"close_socket": True}))

            async def keep_alive() -> None:
                """Keep the dialogue socket alive during upstream text pauses."""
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
                        # TTD v4 can reject short numeric replies such as "5.". HTTP accepts them.
                        # Retry only before any audio reaches the listener.
                        raise _UnsupportedDialogue(localized("streaming.dialogue_streaming_rejected_the_short_reply"))
                    if not total_audio and code in ("unsupported_model", "model_not_supported", "unsupported_endpoint", "feature_not_available", "feature_not_enabled"):
                        raise _UnsupportedDialogue()
                    raise VoiceError(localized("streaming.elevenlabs_rejected_speech_streaming_check_your"))
                if data.get("audio"):
                    if expressions is not None:
                        expressions.align(data.get("alignment"), total_audio / 48000.)
                    audio = odd_byte + base64.b64decode(data["audio"], validate=True)
                    odd_byte = audio[-1:] if len(audio) % 2 else b""
                    audio = audio[:len(audio) - len(odd_byte)]
                    total_audio += len(audio)
                    if audio:
                        yield audio
                if data.get("is_final"):
                    if odd_byte:
                        raise VoiceError(localized("streaming.the_pcm_stream_ended_with_an"))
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
            # Closing the transport aborts generation immediately. A protocol flush would send
            # pending speech.
            with suppress(Exception):
                await socket.close()

    async def _http_sentences(self, replay: _ReplayText, config: VoiceConfig, key: str) -> AsyncGenerator[bytes, None]:
        """Request PCM sentence by sentence from the fallback endpoint in playback order."""
        pending = ""
        previous_ids: list[str] = []

        async def sentences() -> AsyncGenerator[str, None]:
            """Coalesce deltas into speakable sentences and flush remaining text at EOF."""
            nonlocal pending
            async for text in replay.iterate():
                pending += text
                while True:
                    # Keep tags and decimal separators attached when there is no intervening
                    # whitespace.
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
                    raise VoiceError(localized("streaming.elevenlabs_returned_an_incomplete_pcm_stream"))
                request_id = response.headers.get("request-id")
                if request_id:
                    previous_ids.append(request_id)

    async def aclose(self) -> None:
        """Release the HTTP connection pool when this instance owns it."""
        if self._owns_client:
            await self.client.aclose()
