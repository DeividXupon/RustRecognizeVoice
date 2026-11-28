"""Stream replies and synthesized speech, and cancel obsolete network and playback tasks."""

from __future__ import annotations

import asyncio
import math
import threading
import time
import wave
from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing

from xupon.bootstrap.regional import message as localized
from xupon.conversation.ports import ReplyGenerator, StreamContext
from xupon.voice_interaction.events import EventPublisher
from xupon.voice_interaction.speech_output.error_audio import load_error_clip
from xupon.voice_interaction.speech_output.output import AsyncOutput, OutputDevice, pcm_chunks
from xupon.voice_interaction.speech_output.ports import SpeechSynthesizer
from xupon.voice_interaction.speech_output.reactions import ExpressionTrack
from xupon.voice_interaction.speech_output.synthesis import stream_to_output
from xupon.voice_interaction.speech_output.waiting_audio import WaitingAudioBank
from xupon.voice_interaction.speech_output.waiting_playback import FAST_TEXT_SECONDS, WaitingPlayback
from xupon.voice_interaction.turns.state import Metrics, Turn


class ResponseRuntime:
    """Own a dedicated asyncio loop for model output, synthesis, playback and cancellation."""

    def __init__(
        self, host: OutputDevice, answers: ReplyGenerator | None, voice: SpeechSynthesizer | None,
        bank: WaitingAudioBank | None, publish: EventPublisher, queue_chunks: int = 40,
    ) -> None:
        """Start the loop thread and wait until shared output is ready for turn scheduling."""
        self.host, self.answers, self.voice, self.bank = host, answers, voice, bank
        self.error_clip = load_error_clip()
        self.publish, self.queue_chunks = publish, queue_chunks
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.current: Turn | None = None
        self.task: asyncio.Task[None] | None = None
        self.output: AsyncOutput
        self.last_chime = -math.inf
        self.chime_tasks: set[asyncio.Task[None]] = set()
        self.thread = threading.Thread(target=self._run, name="xupon-pipeline", daemon=True)
        self.thread.start()
        if not self.ready.wait(5):
            raise RuntimeError(localized("response.the_voice_pipeline_did_not_start"))

    def _run(self) -> None:
        """Initialize audio tasks on their owning loop and run until shutdown."""
        asyncio.set_event_loop(self.loop)
        async def initialize() -> None:
            """Construct loop-bound playback and optional waiting-audio coordination."""
            self.output = AsyncOutput(self.host, self.publish)
            self.waiting = WaitingPlayback(self.output, self.bank, self.publish) if self.bank is not None else None
            self.ready.set()
        self.loop.run_until_complete(initialize())
        self.loop.run_forever()
        self.loop.close()

    def start(self, turn: Turn) -> None:
        """Schedule the supplied turn on the runtime thread."""
        def schedule() -> None:
            """Cancel the previous turn before starting the new response task."""
            self._cancel()
            self.current = turn
            self.task = asyncio.create_task(self._respond(turn))
        self.loop.call_soon_threadsafe(schedule)

    def _cancel(self) -> None:
        """Invalidate the current turn and cancel its response and outstanding chime tasks."""
        for task in tuple(self.chime_tasks):
            task.cancel()
        if self.current:
            self.current.cancelled = True
        if self.task and not self.task.done():
            self.task.cancel()

    def cancel(self) -> None:
        """Request full cancellation safely from the capture thread."""
        self.loop.call_soon_threadsafe(self._cancel)

    def stop_voice(self) -> None:
        """Suppress speech while preserving any text response still in progress."""
        def stop() -> None:
            """Cancel audio-only tasks on their owning event loop."""
            for task in tuple(self.chime_tasks):
                task.cancel()
            turn = self.current
            if turn and not turn.cancelled:
                turn.suppressed = True
                for audio_task in tuple(turn.audio_tasks):
                    audio_task.cancel()
                self.publish("voice", id=turn.id, phase="cancelled")
        self.loop.call_soon_threadsafe(stop)

    async def _respond(self, turn: Turn) -> None:
        """Stream visible text and synthesis deltas, propagating completion, tool progress and cancellation."""
        from xupon.conversation.ports import AnswerError
        from xupon.voice_interaction.devices.errors import AudioHostError
        from xupon.voice_interaction.speech_output.legacy import has_research_sources
        from xupon.voice_interaction.speech_output.ports import VoiceError
        from xupon.voice_interaction.speech_output.reactions import IncrementalSpeechParser
        parser = IncrementalSpeechParser()
        expressions = ExpressionTrack()
        text_queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=64)
        speak = filler = None
        outcome = "done"
        farewell_kind = "incomplete" if turn.clarify else "answered"
        llm_started = time.monotonic()
        decides_intent = getattr(self.answers, "supports_response_intent", False) is True
        if not decides_intent and not turn.clarify:
            turn.waiting_allowed.set()
        self.publish("answer", id=turn.id, phase="generating")
        if self.voice:
            self.publish("voice", id=turn.id, phase="generating")
            speak = asyncio.create_task(stream_to_output(self.voice, self.output, self.queue_chunks,
                                                       self.publish, turn, text_queue, expressions))
            turn.audio_tasks.add(speak)
            if self.waiting and not turn.clarify and not turn.local_reply:
                filler = asyncio.create_task(self.waiting.filler(turn))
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
            context: StreamContext = {"conversation_id": turn.conversation_id} if turn.conversation_id else {}
            if getattr(self.answers, "uses_intent_router", False) is True and turn.memory_token:
                context["turn_id"] = turn.memory_token
            if getattr(self.answers, 'supports_people_context', False) is True:
                context['speaker'] = turn.speaker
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
            elif self.answers is not None:
                stream = self.answers.stream(turn.question, turn.history, **context)
            else:
                return
            async with aclosing(stream) as answer_stream:
                async for delta in answer_stream:
                    if isinstance(delta, dict):
                        if delta.get("event") == "registration_started":
                            self.publish("registration_started", id=turn.id)
                            continue
                        if delta.get("event") == "routed_reset":
                            self.publish("routed_reset", id=turn.id, session_id=delta["session_id"])
                            continue
                        if delta.get("event") == "secret_required":
                            self.publish("secret_required", id=turn.id, profile_id=delta["profile_id"],
                                         call=delta["call"], session=delta["session"], prompt=delta["prompt"])
                            continue
                        if delta.get("event") == "notice":
                            self.publish("notice", id=turn.id, message=delta.get("message", ""), error=delta.get("error", False))
                            continue
                        phase = delta.get("phase")
                        event = delta.get("event")
                        if isinstance(event, str) and isinstance(phase, str) and event in ("weather", "calendar", "ntfy") and phase in ("searching", "done", "error"):
                            turn.research_failed = phase == "error"
                            turn.metrics.mark(event + "_" + phase)
                            self.publish(event, id=turn.id, phase=phase,
                                         message=delta.get("message", ""), data=delta.get("data"))
                            continue
                        if delta.get("event") != "research" or phase not in ("searching", "done", "error"):
                            raise AnswerError(localized("response.the_reply_generator_returned_an_invalid"))
                        if delta.get("tool") == "play_tv":
                            turn.research_failed = phase == "error"
                            turn.metrics.mark("play_tv_" + phase)
                            self.publish("research", id=turn.id, tool="play_tv", phase=phase,
                                         query=delta.get("query", ""), message=delta.get("message", ""), sources=[])
                            continue
                        turn.research_failed = phase == "error"
                        turn.research_started.set()
                        if (phase == "done" and has_research_sources(delta.get("sources"))
                                and not turn.research_found.is_set()):
                            turn.research_found.set()
                            if self.voice and self.waiting and not turn.suppressed and not turn.cancelled:
                                turn.found_task = asyncio.create_task(self.waiting.announce_research_found(turn))
                                turn.audio_tasks.add(turn.found_task)
                        turn.metrics.mark("research_" + phase)
                        self.publish("research", id=turn.id, phase=phase,
                                     query=delta.get("query", ""), message=delta.get("message", ""),
                                     sources=delta.get("sources", []))
                        continue
                    turn.metrics.mark("llm_first_token")
                    visible, speech = parser.feed(delta)
                    turn.text += visible
                    if visible:
                        self.publish("answer", id=turn.id, phase="generating", text=turn.text)
                    if speech:
                        await send_text(speech)
            visible, speech = parser.finish()
            turn.text += visible
            if not turn.text.strip():
                raise AnswerError(localized("response.the_reply_generator_returned_no_answer"))
            # End the deadline when the text is complete, before waiting for audio synthesis or
            # playback.
            turn.fast_text = time.monotonic() - llm_started < FAST_TEXT_SECONDS
            if turn.fast_text and filler and not filler.done() and not turn.preset_committed:
                filler.cancel()
            if speech:
                await send_text(speech)
            await send_text(None)
            turn.metrics.mark("llm_done")
            self.publish("answer", id=turn.id, phase="done", text=turn.text)
            if speak:
                try:
                    await speak
                except asyncio.CancelledError:
                    if not turn.suppressed:
                        raise
                except Exception as error:
                    outcome = "voice_error"
                    self.publish("voice", id=turn.id, phase="error",
                                 message=str(error) if isinstance(error, (VoiceError, AudioHostError)) else
                                 localized("response.speech_could_not_finish_the_written"))
            turn.ready.set()
            if filler and not filler.done() and not turn.preset_committed:
                filler.cancel()
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except Exception as error:
            outcome = "answer_error"
            self.publish("answer", id=turn.id, phase="error", text=turn.text,
                         message=str(error) if isinstance(error, AnswerError) else
                         localized("response.unable_to_complete_the_reply_try"))
            self.publish("voice", id=turn.id, phase="cancelled")
        finally:
            turn.response_finished = True
            for task in turn.audio_tasks:
                # Let an already queued preset finish after a network error. A new wake, Space or
                # shutdown can still interrupt it.
                if (task is filler and turn.preset_committed and outcome != "cancelled"
                        and not turn.cancelled and not turn.suppressed):
                    continue
                if not task.done():
                    task.cancel()
            await asyncio.gather(*turn.audio_tasks, return_exceptions=True)
            if outcome in ("answer_error", "voice_error"):
                await self._error_notice(turn)
            turn.metrics.finish(outcome)
            if not turn.cancelled and outcome != "cancelled":
                self.publish("_response_complete", id=turn.id, outcome=outcome,
                             farewell_kind=None if turn.research_failed else farewell_kind)

    async def _error_notice(self, turn: Turn) -> None:
        """Play a local error clip when the current turn still owns output."""
        if not self.voice or not self.error_clip or turn.cancelled or turn.suppressed:
            return
        clip = self.error_clip
        try:
            with wave.open(str(clip["path"]), "rb") as reader:
                pcm = reader.readframes(reader.getnframes())
            def started() -> None:
                """Mark physical playback of the error notice."""
                self.publish("error_notice", id=turn.id, playing=True)
            task = asyncio.create_task(self.output.play(turn, pcm_chunks(pcm), started))
            turn.audio_tasks.add(task)
            try:
                await task
            except asyncio.CancelledError:
                if not turn.suppressed:
                    raise
        except asyncio.CancelledError:
            raise
        except Exception:
            self.publish("notice", message=localized("response.unable_to_play_the_error_alert"), error=False)
        finally:
            self.publish("error_notice", id=turn.id, playing=False)

    def notify_error(self, turn: Turn) -> None:
        """Schedule a local failure notice on the output loop."""
        def schedule() -> None:
            """Replace obsolete output with the current error notice."""
            self._cancel()
            self.current = turn
            self.task = asyncio.create_task(self._error_notice(turn))
        self.loop.call_soon_threadsafe(schedule)

    def farewell(self, turn_id: int, valid: Callable[[], bool], kind: str = "answered") -> None:
        """Schedule an outcome-specific goodbye and recheck eligibility before playback."""
        async def play() -> None:
            """Load and play the selected farewell only while the turn remains valid."""
            if not self.voice or not self.bank or not valid():
                return
            clip = self.bank.farewell_clip(kind)
            if clip is None:
                return
            turn = Turn(turn_id, "", [], Metrics(turn_id, "/dev/null"))
            try:
                with wave.open(str(clip["path"]), "rb") as reader:
                    pcm = reader.readframes(reader.getnframes())
                def started() -> None:
                    """Mark the farewell as played after device acknowledgement."""
                    assert self.bank is not None
                    self.bank.played(clip)
                    self.publish("farewell_started", id=turn_id, message=clip["label"])
                if await self.output.play(turn, pcm_chunks(pcm), started, skip=lambda: not valid(),
                                          expressions=ExpressionTrack(clip.get("script", ""), len(pcm)/48000.)):
                    if valid():
                        self.publish("voice", id=turn_id, phase="done")
            except asyncio.CancelledError:
                raise
            except Exception:
                if valid():
                    self.publish("voice", id=turn_id, phase="error",
                                 message=localized("response.unable_to_play_the_farewell"))
        def schedule() -> None:
            """Track the farewell task so a new turn can interrupt it."""
            task = asyncio.create_task(play())
            self.chime_tasks.add(task)
            task.add_done_callback(self.chime_tasks.discard)
        self.loop.call_soon_threadsafe(schedule)

    def attention(self, turn_id: int, reason: str, valid: Callable[[], bool]) -> None:
        """Schedule a local attention cue for an ongoing listening turn."""
        from xupon.voice_interaction.speech_input.transcription import ATTENTION_INTERVAL_S
        async def play() -> None:
            """Recheck eligibility and rate limits before acquiring shared output."""
            if (not self.voice or not self.bank or not self.output.host.supports_barge_in
                    or self.output.lock.locked() or not valid()
                    or time.monotonic() - self.last_chime < ATTENTION_INTERVAL_S):
                return
            clip = self.bank.listening_clip()
            if clip is None:
                return
            turn = Turn(turn_id, "", [], Metrics(turn_id, "/dev/null"))
            playback = None
            try:
                with wave.open(str(clip["path"]), "rb") as reader:
                    pcm = reader.readframes(reader.getnframes())
                def started() -> None:
                    """Record the cue's actual start time for subsequent rate limiting."""
                    self.last_chime = time.monotonic()
                    assert self.bank is not None
                    self.bank.played(clip)
                    self.publish("chime_played", id=turn_id, reason=f"{clip['label']} · {reason}")
                playback = asyncio.create_task(self.output.play(
                    turn, pcm_chunks(pcm), started, skip=lambda: not valid(),
                    expressions=ExpressionTrack(clip.get("script", ""), len(pcm)/48000.)))
                while not playback.done():
                    if not valid():
                        playback.cancel()
                        break
                    await asyncio.sleep(.02)
                await playback
            except asyncio.CancelledError:
                raise
            except Exception:
                self.publish("notice", message=localized("response.the_listening_alert_is_unavailable_listening"), error=False)
            finally:
                if playback:
                    playback.cancel()
                    await asyncio.gather(playback, return_exceptions=True)
        def schedule() -> None:
            """Register the attention task with turn cancellation."""
            task = asyncio.create_task(play())
            self.chime_tasks.add(task)
            task.add_done_callback(self.chime_tasks.discard)
        self.loop.call_soon_threadsafe(schedule)

    def chime(self, turn_id: int, reason: str, valid: Callable[[], bool]) -> None:
        """Schedule a short tone for an active valid capture."""
        async def play() -> None:
            """Enforce the chime interval and serialize tone playback with other audio."""
            from xupon.voice_interaction.speech_output.chime import chime_pcm
            now = time.monotonic()
            if now - self.last_chime < 3.5 or self.output.lock.locked() or not valid():
                return
            self.last_chime = now
            turn = Turn(turn_id, "", [], Metrics(turn_id, "/dev/null"))
            def started() -> None:
                """Publish acknowledgement after the device starts the tone."""
                if valid():
                    self.publish("chime_played", id=turn_id, reason=reason)
            try:
                await self.output.play(turn, pcm_chunks(chime_pcm(24000)), started,
                                       skip=lambda: not valid(), meter=False)
            except Exception:
                self.publish("notice", message=localized("response.unable_to_play_the_chime"), error=False)
        def schedule() -> None:
            """Track the chime task until completion or interruption."""
            task = asyncio.create_task(play())
            self.chime_tasks.add(task)
            task.add_done_callback(self.chime_tasks.discard)
        self.loop.call_soon_threadsafe(schedule)

    def close(self) -> None:
        """Shut down loop-owned clients and output before joining the runtime thread."""
        async def shutdown() -> None:
            """Cancel pending tasks and close speech, writer and playback resources on their owning loop."""
            self._cancel()
            pending = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            await self.output.close()
            for provider in (self.answers, self.voice):
                if provider is not None:
                    await provider.aclose()
        future = asyncio.run_coroutine_threadsafe(shutdown(), self.loop)
        try:
            future.result(timeout=5)
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(timeout=1)
