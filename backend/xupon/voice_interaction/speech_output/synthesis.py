"""Feed a bounded queue of synthesized audio to the current playback turn."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing, nullcontext

from xupon.voice_interaction.speech_output.cascade import StreamingVoiceCascade
from xupon.storage.spans import provider_attempt
from xupon.voice_interaction.events import EventPublisher
from xupon.voice_interaction.speech_output.output import AsyncOutput
from xupon.voice_interaction.speech_output.ports import (
    AlignedSpeechSynthesizer,
    FixedPromptSynthesizer,
    SpeechSynthesizer,
)
from xupon.voice_interaction.speech_output.reactions import ExpressionTrack
from xupon.voice_interaction.turns.state import Turn


async def stream_to_output(
    voice: SpeechSynthesizer,
    output: AsyncOutput,
    queue_chunks: int,
    publish: EventPublisher,
    turn: Turn,
    text_queue: asyncio.Queue[str | None],
    expressions: ExpressionTrack,
) -> None:
    """Consume reply text, synthesize bounded PCM and hand it to the active turn's output."""

    async def text_stream(first: str) -> AsyncGenerator[str, None]:
        """Present the already-dequeued first delta followed by further text until the sentinel."""
        yield first
        while True:
            item = await text_queue.get()
            if item is None:
                return
            yield item

    audio_queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=queue_chunks)

    async def synthesize() -> None:
        """Start synthesis only after text arrives, then signal first audio and completion."""
        try:
            # Research can outlast an idle TTS connection. Presets are local, so open synthesis
            # when reply text first becomes available.
            first_text = await text_queue.get()
            if first_text is None:
                return
            from xupon.features.people.registration import FIXED_PROMPTS

            if turn.local_reply in FIXED_PROMPTS and isinstance(
                voice, FixedPromptSynthesizer
            ):
                source = voice.fixed_prompt(turn.local_reply)
            elif (
                isinstance(voice, AlignedSpeechSynthesizer)
                and voice.supports_expression_alignment
            ):
                source = voice.stream(text_stream(first_text), expressions=expressions)
            else:
                source = voice.stream(text_stream(first_text))
            audio_bytes = 0
            config = getattr(voice, "config", None)
            model = config.get("model") if isinstance(config, dict) else None
            identification = getattr(voice, "provider", "elevenlabs")
            with (
                nullcontext()
                if isinstance(voice, StreamingVoiceCascade)
                else provider_attempt(
                    identification,
                    "tts",
                    model if isinstance(model, str) else None,
                    operation="synthesize",
                )
            ):
                async with aclosing(source) as voice_stream:
                    async for audio in voice_stream:
                        audio_bytes += len(audio)
                        if audio:
                            turn.metrics.mark("tts_first_audio")
                            turn.ready.set()
                        for offset in range(0, len(audio), 4800):
                            await audio_queue.put(audio[offset : offset + 4800])
            expressions.duration = audio_bytes / 48000.0
        finally:
            # Cancellation must release producers even when the queue is full and its consumer has
            # exited.
            if (task := asyncio.current_task()) is not None and not task.cancelling():
                await audio_queue.put(None)

    producer = asyncio.create_task(synthesize())
    try:
        first = await audio_queue.get()
        if first is None:
            await producer
            return

        async def chunks() -> AsyncGenerator[bytes, None]:
            """Drain PCM in order and stop at the producer's terminal sentinel."""
            yield first
            while True:
                item = await audio_queue.get()
                if item is None:
                    return
                yield item

        def started() -> None:
            """Mark audible reply latency when the device acknowledges playback."""
            turn.metrics.mark("reply_started")
            publish("voice", id=turn.id, phase="playing")

        if turn.found_task is not None:
            await turn.found_task
        await output.play(turn, chunks(), started, expressions=expressions, reply=True)
        await producer
        turn.metrics.mark("reply_drained")
        publish("voice", id=turn.id, phase="done")
    finally:
        producer.cancel()
        await asyncio.gather(producer, return_exceptions=True)
