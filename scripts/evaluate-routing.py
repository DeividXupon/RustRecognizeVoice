#!/usr/bin/env python3
"""Compare the combined model and isolated router using fixed bilingual transcripts and simulated actions."""

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from routing_evaluation import (
    Call,
    Dialogues,
    Language,
    Observation,
    load_dialogues,
    score,
)

CHECKOUT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CHECKOUT / "backend"))

from xupon.conversation.ports import HistoryItem  # noqa: E402
from xupon.conversation.routing.contracts import (  # noqa: E402
    Clarification,
    IntentRouter,
    RouteContext,
    RouteStep,
    ToolSpec,
    validate_steps,
)
from xupon.conversation.tools import ToolCall, ToolServices  # noqa: E402
from xupon.voice_interaction.speech_output.ports import SpeechSynthesizer  # noqa: E402

CORPUS = CHECKOUT / "tests/fixtures/routing-dialogues.json"
Stream = AsyncGenerator[str | dict[str, object], None]
Callback = Callable[[str], None]


class RecordedTools:
    """Record typed invocations without performing the real household operation."""

    def __init__(self) -> None:
        """Start a fresh call ledger for this evaluation."""
        self.calls: list[Call] = []

    async def forecast(self, args: dict[str, object]) -> dict[str, object]:
        """Record normalized weather arguments and return fixture evidence."""
        self.calls.append(Call.capture("consultar_clima", args))
        return {
            "location": args.get("local"),
            "temperature_c": 20,
            "summary": "Clear sky",
        }

    async def search(
        self, query: str, *, conversation_id: str | None = None
    ) -> dict[str, object]:
        """Record a web query and return a synthetic source."""
        self.calls.append(Call.capture("consultar_web", {"consulta": query}))
        return {
            "text": "The simulation found an example source.",
            "sources": [{"title": "Example source", "url": "https://example.com/"}],
        }

    async def aclose(self) -> None:
        """Complete the async fixture lifecycle without external resources."""
        pass

    def close(self) -> None:
        """Complete the synchronous fixture lifecycle."""
        pass


class ObservedRouter:
    """Capture the classified paths and tool selections produced by the measured router."""

    def __init__(self, router: IntentRouter) -> None:
        """Wrap the configured router and start separate observation lists."""
        self.router = router
        self.attempts: list[tuple[str, ...]] = []
        self.error = ""

    async def classify(
        self, text: str, routes: Sequence[str], context: RouteContext = ()
    ) -> tuple[RouteStep, ...]:
        """Record the classification returned for the current utterance and offered paths."""
        try:
            steps = validate_steps(
                text, await self.router.classify(text, routes, context), routes
            )
        except Exception as problem:
            self.error = type(problem).__name__
            raise
        self.attempts.append(tuple(step.path for step in steps))
        return steps

    async def select(
        self,
        step: RouteStep,
        tools: Sequence[ToolSpec],
        context: RouteContext = (),
        hints: str = "",
    ) -> ToolCall | Clarification:
        """Observe the branch's proposed tool call or clarification."""
        from xupon.conversation.routing.catalogue import validate_call

        try:
            choice = await self.router.select(step, tools, context, hints)
            return (
                validate_call(choice, tools) if isinstance(choice, ToolCall) else choice
            )
        except Exception as problem:
            self.error = type(problem).__name__
            raise

    async def aclose(self) -> None:
        """Release the wrapped router."""
        await self.router.aclose()


@dataclass
class Output:
    """Record the first text and completed output for one measured turn."""

    text_seen: bool = False
    errors: list[str] = field(default_factory=list)

    async def words(self, stream: Stream) -> AsyncGenerator[str, None]:
        """Pass visible deltas to synthesis while observing text timing and progress events."""
        async with aclosing(stream):
            async for item in stream:
                if isinstance(item, str):
                    self.text_seen |= bool(item.strip())
                    yield item
                elif item.get("phase") == "error":
                    self.errors.append(str(item.get("event", "tool_error")))


async def measure(
    stream: Stream, voice: SpeechSynthesizer | None, started: float, output: Output
) -> float | None:
    """Consume one answer stream and optionally its synthesis to measure first text and audio delivery."""
    elapsed: float | None = None
    async with aclosing(output.words(stream)) as words:
        if voice is None:
            async for _ in words:
                pass
        else:
            async with aclosing(voice.stream(words)) as audio:
                async for chunk in audio:
                    if chunk and elapsed is None:
                        elapsed = round((time.monotonic() - started) * 1000, 1)
            if elapsed is None:
                output.errors.append("NoAudio")
    if not output.text_seen:
        output.errors.append("NoReply")
    return elapsed


def effective_paths(
    attempts: tuple[tuple[str, ...], ...],
    calls: tuple[Call, ...],
    intents: list[str],
    text_seen: bool,
) -> tuple[str, ...]:
    """Resolve the observed route sequence using classification attempts, calls and fallback evidence."""
    if attempts and attempts[-1][0] not in ("needs_context", "clarify"):
        return attempts[-1]
    # The combined model exposes tool calls and the responder's answer/clarify mode.
    # An unsolicited plain-text response is observable as text even without an intent callback.
    by_tool = {"consultar_web": "research.web", "consultar_clima": "tools.weather"}
    selected = tuple(by_tool[call.name] for call in calls)
    if "clarify" in intents:
        return (*selected, "clarify")
    if selected:
        return selected
    return ("conversation.answer",) if text_seen else ()


async def run_variant(
    variant: str,
    dialogues: Dialogues,
    language: Language,
    project: str | None,
    with_audio: bool,
) -> list[Observation]:
    """Run one architecture on complete fixture dialogues, retaining their conversational order."""
    from xupon.adapters.llm.gemini.streaming import GoogleStreamingAnswers
    from xupon.adapters.llm.gemini.text import GeminiTextWriter
    from xupon.bootstrap.router import build_router
    from xupon.conversation.routing.coordinator import RouteCoordinator
    from xupon.conversation.routing.replies import RoutedAnswers

    tools = RecordedTools()
    # Model a single recognized caller for both designs. The routed path only retains
    # named conversational subjects when that same speaker may reuse them privately.
    speaker: dict[str, object] = {
        "phase": "known",
        "speaker_id": "synthetic-benchmark-speaker",
    }
    observed = None
    if variant == "previous":
        previous = GoogleStreamingAnswers(
            project, voice_enabled=with_audio, research=tools, weather=tools
        )
        close = previous.aclose

        def open_stream(
            text: str,
            history: Sequence[HistoryItem],
            session: str,
            turn: str,
            callback: Callback,
        ) -> Stream:
            """Run the combined model with the same history and synthetic speaker as the router."""
            return previous.stream(
                text,
                history,
                conversation_id=session,
                on_intent=callback,
                speaker=speaker,
            )
    else:
        observed = ObservedRouter(build_router(project))
        routed = RoutedAnswers(
            RouteCoordinator(observed, context_limit=int(variant)),
            GeminiTextWriter(project, voice_enabled=with_audio),
            ToolServices(weather=tools, research=tools),
        )
        close = routed.aclose

        def open_stream(
            text: str,
            history: Sequence[HistoryItem],
            session: str,
            turn: str,
            callback: Callback,
        ) -> Stream:
            """Open this variant's reply stream with the shared fixture inputs."""
            return routed.stream(
                text,
                history,
                conversation_id=session,
                turn_id=turn,
                on_intent=callback,
                speaker=speaker,
            )

    voice: SpeechSynthesizer | None = None
    rows: list[Observation] = []
    try:
        if with_audio:
            from xupon.adapters.tts.elevenlabs.streaming import ElevenStreamingVoice

            voice = ElevenStreamingVoice()
        for dialogue_id, dialogue in enumerate(dialogues):
            history: list[HistoryItem] = []
            session = uuid4().hex
            for index, case in enumerate(dialogue):
                text, reference = case.transcript(language)
                tools.calls.clear()
                intents: list[str] = []
                if observed:
                    observed.attempts.clear()
                    observed.error = ""
                output = Output()
                audio_ms = None
                started = time.monotonic()
                try:
                    stream = open_stream(
                        text,
                        tuple(history),
                        session,
                        f"{session}:{index}",
                        intents.append,
                    )
                    audio_ms = await measure(stream, voice, started, output)
                except Exception as problem:
                    output.errors.append(type(problem).__name__)
                if observed and observed.error:
                    output.errors.insert(0, observed.error)
                error = output.errors[0] if output.errors else ""
                calls = tuple(tools.calls)
                attempts = tuple(observed.attempts) if observed else ()
                paths = effective_paths(attempts, calls, intents, output.text_seen)
                rows.append(
                    Observation(
                        dialogue_id,
                        index,
                        case,
                        paths,
                        calls,
                        attempts,
                        "clarify" in intents,
                        error,
                        audio_ms,
                    )
                )
                # Every compared model sees identical reference dialogue. A variant's own guessed
                # reply is never promoted to evidence. New routing records still come from its executor.
                history.extend(
                    (
                        {"role": "user", "text": text},
                        {"role": "model", "text": reference},
                    )
                )
    finally:
        try:
            await close()
        finally:
            if voice:
                await voice.aclose()
    return rows


def main() -> None:
    """Parse evaluation options and write the comparison report for the selected inputs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        action="store_true",
        help="Send the fixture questions to the configured models.",
    )
    parser.add_argument(
        "--with-tts",
        action="store_true",
        help="Also synthesize audio to measure time to first delivered PCM.",
    )
    parser.add_argument("--language", choices=("en", "pt"), default="en")
    parser.add_argument(
        "--variant", choices=("previous", "0", "1", "2", "4", "all"), default="all"
    )
    parser.add_argument("--project")
    args = parser.parse_args()
    if args.with_tts and not args.live:
        parser.error("--with-tts requires --live")
    dialogues = load_dialogues(CORPUS)
    variants = (
        ["previous", "0", "1", "2", "4"] if args.variant == "all" else [args.variant]
    )
    if not args.live:
        print(
            json.dumps(
                {
                    "dry_run": True,
                    "turns_per_variant": sum(map(len, dialogues)),
                    "variants": variants,
                    "language": args.language,
                    "remote_requests": 0,
                }
            )
        )
        return
    root = Path(os.environ.get("XUPON_ROOT") or CHECKOUT).expanduser().resolve()
    os.chdir(root)
    os.environ["XUPON_SPEECH_LANGUAGE"] = "pt-BR" if args.language == "pt" else "en-US"
    os.environ["XUPON_UI_LANGUAGE"] = "pt-BR" if args.language == "pt" else "en"
    for variant in variants:
        rows = asyncio.run(
            run_variant(variant, dialogues, args.language, args.project, args.with_tts)
        )
        print(
            json.dumps(
                {
                    "variant": variant,
                    "summary": score(rows),
                    "turns": [r.report() for r in rows],
                },
                ensure_ascii=False,
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
