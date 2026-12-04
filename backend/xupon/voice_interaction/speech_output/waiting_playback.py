"""Play local feedback clips while a model turn is still generating."""

from __future__ import annotations

import asyncio
import wave
from collections.abc import AsyncGenerator

from xupon.bootstrap.regional import message as localized
from xupon.voice_interaction.events import EventPublisher
from xupon.voice_interaction.speech_output.output import AsyncOutput, pcm_chunks
from xupon.voice_interaction.speech_output.reactions import ExpressionTrack
from xupon.voice_interaction.speech_output.waiting_audio import Clip, WaitingAudioBank
from xupon.voice_interaction.turns.state import Turn

FAST_TEXT_SECONDS = 0.3


class WaitingPlayback:
    """Coordinate optional waiting and research audio with the real reply."""

    def __init__(
        self, output: AsyncOutput, bank: WaitingAudioBank, publish: EventPublisher
    ) -> None:
        """Bind the shared output so a preset and reply cannot play over one another."""
        self.output, self.bank, self.publish = output, bank, publish

    async def _play_preset(
        self, turn: Turn, clip: Clip, research: bool = False, found: bool = False
    ) -> bool:
        """Play a local clip only while its owning turn still needs the cue. Return whether it played."""
        metric = (
            "research_found" if found else "research_preset" if research else "preset"
        )
        committed_here = False
        try:
            with wave.open(str(clip["path"]), "rb") as reader:
                pcm = reader.readframes(reader.getnframes())

            def started() -> None:
                """Record the selected clip and publish its label when playback actually starts."""
                self.bank.played(clip)
                turn.metrics.mark(metric + "_started")
                self.publish(
                    "voice", id=turn.id, phase="waiting", message=clip["label"]
                )

            def committed() -> None:
                """Mark the preset as committed under the output lock."""
                nonlocal committed_here
                committed_here = True
                turn.preset_committed = True

            def skip() -> bool:
                """Recheck turn progress after acquiring output to avoid playing a stale cue."""
                if found:
                    # Finish the acknowledgement before playing the reply, even if TTS became ready
                    # during the source announcement.
                    return turn.research_failed or turn.response_finished
                return (
                    turn.fast_text
                    or turn.ready.is_set()
                    or turn.research_found.is_set()
                    or (
                        research
                        and (
                            bool(turn.text.strip())
                            or turn.research_failed
                            or turn.response_finished
                        )
                    )
                )

            if await self.output.play(
                turn,
                pcm_chunks(pcm),
                started,
                skip=skip,
                on_commit=committed,
                expressions=ExpressionTrack(clip.get("script", ""), len(pcm) / 48000.0),
            ):
                turn.metrics.mark(metric + "_drained")
                self.publish("voice", id=turn.id, phase="generating")
                return True
        except asyncio.CancelledError:
            raise
        except Exception:
            self.publish(
                "notice",
                message=localized(
                    "waiting_playback.waiting_audio_unavailable_the_reply_continues"
                ),
                error=False,
            )
        finally:
            if committed_here:
                turn.preset_committed = False
        return False

    async def filler(self, turn: Turn) -> None:
        """Delay the filler until the fast-reply window expires and choose the current research or waiting cue."""
        # Give the text its full 300 ms window even when delay_ms is shorter.
        await asyncio.sleep(max(self.bank.delay_s, FAST_TEXT_SECONDS))
        await turn.waiting_allowed.wait()
        if (
            turn.fast_text
            or turn.clarify
            or turn.ready.is_set()
            or turn.suppressed
            or turn.cancelled
            or turn.research_found.is_set()
        ):
            return
        clip = self.bank.choose()
        if clip is None or not await self._play_preset(turn, clip):
            return
        # Keep the first waiting message intact. Cancel the later cue on interruption or reply
        # readiness. Research may finish before the final text is written.
        if turn.response_finished or turn.research_found.is_set():
            return
        await turn.research_started.wait()
        await asyncio.sleep(0.4)
        if (
            turn.response_finished
            or turn.text.strip()
            or turn.ready.is_set()
            or turn.suppressed
            or turn.cancelled
            or turn.research_failed
            or turn.research_found.is_set()
        ):
            return
        research_clip = self.bank.research_clip()
        if research_clip is not None and await self._play_preset(
            turn, research_clip, research=True
        ):
            await self._play_research_loop(turn)

    async def announce_research_found(self, turn: Turn) -> None:
        """Announce usable sources when the response has yet to finish."""
        clip = self.bank.research_found_clip()
        if clip is None or not await self._play_preset(turn, clip, found=True):
            return
        # Only the spoken cue holds the reply gate. Humming and typing run in a separate
        # cancellable task so a loop cannot delay the reply.
        if not (
            turn.ready.is_set()
            or turn.cancelled
            or turn.suppressed
            or turn.research_failed
            or turn.response_finished
        ):
            background = asyncio.create_task(
                self._play_research_loop(turn, after_found=True)
            )
            turn.audio_tasks.add(background)

    async def _play_research_loop(self, turn: Turn, after_found: bool = False) -> None:
        """Repeat the local loop only until the relevant reply or research stage is ready."""
        from xupon.voice_interaction.speech_output.legacy import research_loop_pcm

        clip = self.bank.research_loop()
        if clip is None:
            return

        def finished() -> bool:
            """Stop the loop when its owning stage is complete or interrupted."""
            return (
                turn.ready.is_set()
                or turn.cancelled
                or turn.suppressed
                or turn.research_failed
                or turn.response_finished
                or (turn.research_found.is_set() and not after_found)
            )

        if finished():
            return
        playback = None
        try:
            pcm = research_loop_pcm(clip)

            async def repeating() -> AsyncGenerator[bytes, None]:
                """Yield PCM chunks repeatedly while the stage remains active."""
                # Leave a small WASAPI margin without buffering whole cycles, so the ready reply
                # can take over immediately.
                loop = asyncio.get_running_loop()
                started, sent_seconds = loop.time(), 0.0
                while True:
                    for offset in range(0, len(pcm), 4800):
                        chunk = pcm[offset : offset + 4800]
                        yield chunk
                        sent_seconds += len(chunk) / 48000
                        await asyncio.sleep(
                            max(0, sent_seconds - (loop.time() - started) - 0.3)
                        )

            def started() -> None:
                """Publish the loop label after physical output starts."""
                turn.metrics.mark("research_typing_started")
                self.publish(
                    "voice", id=turn.id, phase="waiting", message=clip["label"]
                )

            playback = asyncio.create_task(
                self.output.play(turn, repeating(), started, skip=finished, meter=False)
            )
            while not playback.done() and not finished():
                await asyncio.wait((playback,), timeout=0.02)
            if playback.done():
                await playback
        except asyncio.CancelledError:
            raise
        except Exception:
            self.publish(
                "notice",
                message=localized(
                    "waiting_playback.research_audio_unavailable_the_reply_continues"
                ),
                error=False,
            )
        finally:
            if playback is not None:
                # Interrupt the ambient loop as soon as speech is ready. cancel_output also
                # discards native PCM.
                if (
                    not turn.cancelled
                    and not turn.suppressed
                    and not turn.response_finished
                    and (not playback.done() or not turn.ready.is_set())
                ):
                    self.publish("voice", id=turn.id, phase="generating")
                if not playback.done() and not playback.cancelling():
                    playback.cancel()
                await asyncio.gather(playback, return_exceptions=True)
