"""Synthesize one reply with an ordered selection of voice providers."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterable
from contextlib import aclosing, suppress
from threading import Event

from xupon.provider_chain import ProviderChain
from xupon.storage.spans import provider_attempt
from xupon.voice_interaction.speech_output.ports import (
    AlignedSpeechSynthesizer,
    BatchSpeechSynthesizer,
    Cancelled,
    FixedPromptSynthesizer,
    SpeechSynthesizer,
)
from xupon.voice_interaction.speech_output.reactions import ExpressionTrack
from xupon.voice_interaction.speech_output.replay import ReplayText


class BatchVoiceCascade(ProviderChain[BatchSpeechSynthesizer]):
    """Try each selected provider once before handing a complete WAV to playback."""

    def synthesize(self, text: str, cancelled: Event) -> bytes:
        """Preserve interruption across initialization and failed attempts."""
        for name in self.names:
            if cancelled.is_set():
                raise Cancelled()
            try:
                return self.get(name).synthesize(text, cancelled)
            except Cancelled:
                raise
            except Exception:
                if name == self.last:
                    raise
        raise AssertionError("empty chain")


class StreamingVoiceCascade(ProviderChain[SpeechSynthesizer]):
    """Replay bounded text until one synthesizer delivers its first audio."""

    supports_expression_alignment = True

    def stream(
        self,
        text_iterator: AsyncIterable[str],
        *,
        expressions: ExpressionTrack | None = None,
    ) -> AsyncGenerator[bytes, None]:
        """Forward expression timing to capable voices."""
        return self._render(text_iterator, expressions, None)

    def fixed_prompt(self, text: str) -> AsyncGenerator[bytes, None]:
        """Use the provider's prompt cache when available."""

        async def source() -> AsyncGenerator[str, None]:
            """Offer the same prompt to uncached providers."""
            yield text

        return self._render(source(), None, text)

    async def _render(
        self,
        text: AsyncIterable[str],
        expressions: ExpressionTrack | None,
        prompt: str | None,
    ) -> AsyncGenerator[bytes, None]:
        """Consume upstream text once and never repeat already delivered audio."""
        replay = ReplayText(text)
        producer = asyncio.create_task(replay.produce())
        try:
            for name in self.names:
                delivered = False
                try:
                    # Starting a local model can block. Finish initialization before
                    # cancellation releases the worker-owned service lifecycle.
                    opening = asyncio.create_task(asyncio.to_thread(self.get, name))
                    try:
                        voice = await asyncio.shield(opening)
                    except asyncio.CancelledError:
                        with suppress(Exception):
                            await opening
                        raise
                    with provider_attempt(name, "tts", operation="synthesize"):
                        async with aclosing(replay.iterate()) as tokens:
                            if prompt is not None and isinstance(
                                voice, FixedPromptSynthesizer
                            ):
                                source = voice.fixed_prompt(prompt)
                            elif (
                                expressions is not None
                                and isinstance(voice, AlignedSpeechSynthesizer)
                                and voice.supports_expression_alignment
                            ):
                                source = voice.stream(tokens, expressions=expressions)
                            else:
                                source = voice.stream(tokens)
                            async with aclosing(source):
                                async for chunk in source:
                                    if chunk:
                                        delivered = True
                                        yield chunk
                    return
                except Cancelled:
                    raise
                except Exception:
                    if delivered or replay.error or name == self.last:
                        raise
        finally:
            producer.cancel()
            with suppress(asyncio.CancelledError):
                await producer

    async def aclose(self) -> None:
        """Release transports initialized by this worker."""
        for voice in self.instances.values():
            await voice.aclose()
