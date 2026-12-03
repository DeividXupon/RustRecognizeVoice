"""Stream one turn and publish reply, synthesis and tool progress."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import TYPE_CHECKING

from xupon.bootstrap.regional import message as localized
from xupon.conversation.ports import StreamContext
from xupon.voice_interaction.speech_output.reactions import ExpressionTrack
from xupon.voice_interaction.speech_output.synthesis import stream_to_output
from xupon.voice_interaction.speech_output.waiting_playback import FAST_TEXT_SECONDS
from xupon.voice_interaction.turns.state import Turn

if TYPE_CHECKING:
    from xupon.voice_interaction.turns.response import ResponseRuntime


async def stream_response(runtime: ResponseRuntime, turn: Turn) -> None:
    """Stream visible text and synthesis deltas, propagating completion, tool progress and cancellation."""
    from xupon.conversation.ports import AnswerError
    from xupon.voice_interaction.devices.errors import AudioHostError
    from xupon.voice_interaction.speech_output.legacy import has_research_sources
    from xupon.voice_interaction.speech_output.ports import VoiceError
    from xupon.voice_interaction.speech_output.reactions import (
        IncrementalSpeechParser,
    )

    parser = IncrementalSpeechParser()
    expressions = ExpressionTrack()
    text_queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=64)
    speak = filler = None
    outcome = "done"
    farewell_kind = "incomplete" if turn.clarify else "answered"
    llm_started = time.monotonic()
    decides_intent = getattr(runtime.answers, "supports_response_intent", False) is True
    if not decides_intent and not turn.clarify:
        turn.waiting_allowed.set()
    runtime.publish("answer", id=turn.id, phase="generating")
    if runtime.voice:
        runtime.publish("voice", id=turn.id, phase="generating")
        speak = asyncio.create_task(
            stream_to_output(
                runtime.voice,
                runtime.output,
                runtime.queue_chunks,
                runtime.publish,
                turn,
                text_queue,
                expressions,
            )
        )
        turn.audio_tasks.add(speak)
        if runtime.waiting and not turn.clarify and not turn.local_reply:
            filler = asyncio.create_task(runtime.waiting.filler(turn))
            turn.audio_tasks.add(filler)

    async def send_text(item: str | None) -> None:
        """Wait for synthesis queue space or detect that its consumer already exited."""
        if not speak or turn.suppressed or speak.done():
            return
        if item:
            expressions.add(item)
        put = asyncio.create_task(text_queue.put(item))
        try:
            await asyncio.wait((put, speak), return_when=asyncio.FIRST_COMPLETED)
        finally:
            if not put.done():
                put.cancel()
            await asyncio.gather(put, return_exceptions=True)

    try:
        context: StreamContext = (
            {"conversation_id": turn.conversation_id} if turn.conversation_id else {}
        )
        if (
            getattr(runtime.answers, "uses_intent_router", False) is True
            and turn.memory_token
        ):
            context["turn_id"] = turn.memory_token
        if getattr(runtime.answers, "supports_people_context", False) is True:
            context["speaker"] = turn.speaker
        if (
            getattr(runtime.answers, "supports_request_context", False) is True
            and turn.original_message is not None
        ):
            context["original_message"] = turn.original_message
        if (
            turn.source == "text"
            and getattr(runtime.answers, "supports_request_context", False) is True
        ):
            context["source"] = turn.source
        if decides_intent:

            def decided(intent: str) -> None:
                """Apply intent feedback before deciding whether a waiting preset is warranted."""
                nonlocal farewell_kind
                if intent == "clarify":
                    farewell_kind = "incomplete"
                    turn.clarify = True
                elif intent in ("answer", "tool"):
                    farewell_kind = "answered"
                    if not turn.clarify:
                        turn.waiting_allowed.set()

            context["on_intent"] = decided
        if turn.clarify:
            context["clarify"] = True

        async def local_stream() -> AsyncGenerator[str, None]:
            """Expose a local interview reply through the normal streaming path."""
            yield turn.local_reply

        if turn.local_reply:
            stream: AsyncGenerator[str | dict[str, object], None] = local_stream()
        elif runtime.answers is not None:
            stream = runtime.answers.stream(turn.question, turn.history, **context)
        else:
            return
        async with aclosing(stream) as answer_stream:
            async for delta in answer_stream:
                if isinstance(delta, dict):
                    if delta.get("event") == "registration_started":
                        runtime.publish("registration_started", id=turn.id)
                        continue
                    if delta.get("event") == "routed_reset":
                        runtime.publish(
                            "routed_reset",
                            id=turn.id,
                            session_id=delta["session_id"],
                        )
                        continue
                    if delta.get("event") == "secret_required":
                        runtime.publish(
                            "secret_required",
                            id=turn.id,
                            profile_id=delta["profile_id"],
                            call=delta["call"],
                            session=delta["session"],
                            prompt=delta["prompt"],
                        )
                        continue
                    if delta.get("event") == "notice":
                        runtime.publish(
                            "notice",
                            id=turn.id,
                            message=delta.get("message", ""),
                            error=delta.get("error", False),
                        )
                        continue
                    phase = delta.get("phase")
                    event = delta.get("event")
                    if (
                        isinstance(event, str)
                        and isinstance(phase, str)
                        and event in ("weather", "calendar", "ntfy")
                        and phase in ("searching", "done", "error")
                    ):
                        turn.research_failed = phase == "error"
                        turn.metrics.mark(event + "_" + phase)
                        runtime.publish(
                            event,
                            id=turn.id,
                            phase=phase,
                            message=delta.get("message", ""),
                            data=delta.get("data"),
                        )
                        continue
                    if delta.get("event") != "research" or phase not in (
                        "searching",
                        "done",
                        "error",
                    ):
                        raise AnswerError(
                            localized(
                                "response.the_reply_generator_returned_an_invalid"
                            )
                        )
                    turn.research_failed = phase == "error"
                    turn.research_started.set()
                    if (
                        phase == "done"
                        and has_research_sources(delta.get("sources"))
                        and not turn.research_found.is_set()
                    ):
                        turn.research_found.set()
                        if (
                            runtime.voice
                            and runtime.waiting
                            and not turn.suppressed
                            and not turn.cancelled
                        ):
                            turn.found_task = asyncio.create_task(
                                runtime.waiting.announce_research_found(turn)
                            )
                            turn.audio_tasks.add(turn.found_task)
                    turn.metrics.mark("research_" + phase)
                    runtime.publish(
                        "research",
                        id=turn.id,
                        phase=phase,
                        query=delta.get("query", ""),
                        message=delta.get("message", ""),
                        sources=delta.get("sources", []),
                    )
                    continue
                turn.metrics.mark("llm_first_token")
                visible, speech = parser.feed(delta)
                turn.text += visible
                if visible:
                    runtime.publish(
                        "answer", id=turn.id, phase="generating", text=turn.text
                    )
                if speech:
                    await send_text(speech)
        visible, speech = parser.finish()
        turn.text += visible
        if not turn.text.strip():
            raise AnswerError(
                localized("response.the_reply_generator_returned_no_answer")
            )
        # End the deadline when the text is complete, before waiting for audio synthesis or
        # playback.
        turn.fast_text = time.monotonic() - llm_started < FAST_TEXT_SECONDS
        if (
            turn.fast_text
            and filler
            and not filler.done()
            and not turn.preset_committed
        ):
            filler.cancel()
        if speech:
            await send_text(speech)
        await send_text(None)
        turn.metrics.mark("llm_done")
        runtime.publish("answer", id=turn.id, phase="done", text=turn.text)
        if speak:
            try:
                await speak
            except asyncio.CancelledError:
                if not turn.suppressed:
                    raise
            except Exception as error:
                outcome = "voice_error"
                runtime.publish(
                    "voice",
                    id=turn.id,
                    phase="error",
                    message=str(error)
                    if isinstance(error, (VoiceError, AudioHostError))
                    else localized("response.speech_could_not_finish_the_written"),
                )
        turn.ready.set()
        if filler and not filler.done() and not turn.preset_committed:
            filler.cancel()
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    except Exception as error:
        outcome = "answer_error"
        runtime.publish(
            "answer",
            id=turn.id,
            phase="error",
            text=turn.text,
            message=str(error)
            if isinstance(error, AnswerError)
            else localized("response.unable_to_complete_the_reply_try"),
        )
        runtime.publish("voice", id=turn.id, phase="cancelled")
    finally:
        turn.response_finished = True
        for task in turn.audio_tasks:
            # Let an already queued preset finish after a network error. A new wake, Space or
            # shutdown can still interrupt it.
            if (
                task is filler
                and turn.preset_committed
                and outcome != "cancelled"
                and not turn.cancelled
                and not turn.suppressed
            ):
                continue
            if not task.done():
                task.cancel()
        await asyncio.gather(*turn.audio_tasks, return_exceptions=True)
        if outcome in ("answer_error", "voice_error"):
            await runtime._error_notice(turn)
        turn.metrics.finish(outcome)
        if not turn.cancelled and outcome != "cancelled":
            runtime.publish(
                "_response_complete",
                id=turn.id,
                outcome=outcome,
                farewell_kind=None if turn.research_failed else farewell_kind,
            )
