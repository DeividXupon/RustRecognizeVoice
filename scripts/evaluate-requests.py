#!/usr/bin/env python3
"""Compare classified routing and objective-oriented requests on bilingual fixtures."""

import argparse
import asyncio
import json
import os
import sys
import time
from contextlib import aclosing
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from uuid import uuid4

from request_evaluation import Interaction, Row, load, row, summarize
from routing_evaluation import Call, Language

CHECKOUT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CHECKOUT / "backend"))

from request_benchmark_models import (  # noqa: E402
    LIGHT_PATH,
    ScriptedModel,
    ScriptedWriter,
    SimulatedTools,
)
from xupon.bootstrap.providers import ProviderSettings, ReplyOptions  # noqa: E402
from xupon.bootstrap.routed_replies import (  # noqa: E402
    claude_writer,
    gemini_writer,
    kilo_writer,
    openai_writer,
)
from xupon.bootstrap.router import build_router  # noqa: E402
from xupon.conversation.identifiers import issue_id  # noqa: E402
from xupon.conversation.ports import HistoryItem  # noqa: E402
from xupon.conversation.requests.orchestrator import RequestOrchestrator  # noqa: E402
from xupon.conversation.routing.cascade import WriterCascade  # noqa: E402
from xupon.conversation.routing.contracts import ConfiguredIntentModel  # noqa: E402
from xupon.conversation.routing.coordinator import RouteCoordinator  # noqa: E402
from xupon.conversation.routing.replies import RoutedAnswers, TextWriter  # noqa: E402
from xupon.conversation.tools import ToolServices  # noqa: E402
from xupon.storage import telemetry  # noqa: E402
from xupon.storage.context import turn_id  # noqa: E402
from xupon.storage.database import Database, select_existing  # noqa: E402
from xupon.storage.lifecycle import begin_run  # noqa: E402
from xupon.storage.migration import initialize  # noqa: E402
from xupon.storage.requests import RequestJournal  # noqa: E402

CORPUS = CHECKOUT / "tests/fixtures/request-dialogues.json"


def configured(project: str | None) -> tuple[ConfiguredIntentModel, TextWriter]:
    """Use the configured model and writer pipelines with separate pooled clients."""
    settings = ProviderSettings.load()
    options = ReplyOptions(project, False, None, None, None, None, settings)
    binders = {
        "gemini": lambda: gemini_writer(options).writer,
        "kilo": lambda: kilo_writer(options).writer,
        "claude": lambda: claude_writer(options).writer,
        "openai": lambda: openai_writer(options).writer,
    }
    names = settings.chain("llm", settings.llm)
    writer = (
        WriterCascade({name: binders[name] for name in names}, "writer")
        if len(names) > 1
        else binders[names[0]]()
    )
    return build_router(project, settings=settings), writer


@dataclass(frozen=True, slots=True)
class Observation:
    """Preserve each turn's visible output and tool effects before aggregation."""

    worker_turn: int
    calls: tuple[Call, ...]
    reply: str
    interaction: Interaction
    intent: dict[str, object] | None
    replans: int
    status: str
    latency_ms: float
    error: str


def inspected(
    database: Database, key: str
) -> tuple[dict[str, object] | None, int, str, str]:
    """Read the durable candidate intent, suspension kind and iteration count for a turn."""
    with database.connect(readonly=True) as conn:
        request = conn.execute(
            """SELECT r.id, r.status, r.replan_count FROM requests r
               JOIN request_turns t ON t.request_id=r.id WHERE t.turn_key=?""",
            (key,),
        ).fetchone()
        if request is None:
            return None, 0, "", ""
        outputs = {
            stage: json.loads(payload)
            for stage, payload in conn.execute(
                """SELECT stage,payload FROM request_events
                   WHERE request_id=? AND stage IN ('structured_intent', 'awaiting_user')
                   AND payload IS NOT NULL ORDER BY id""",
                (request["id"],),
            )
        }
    awaiting = outputs.get("awaiting_user", {})
    return (
        outputs.get("structured_intent"),
        request["replan_count"],
        request["status"],
        str(awaiting.get("kind", "")),
    )


def tokens(database: Database, run_id: str, worker_turn: int) -> dict[str, int] | None:
    """Aggregate reported counters for the actual turn, omitting missing usage."""
    result: dict[str, int] = {}
    with database.connect(readonly=True) as conn:
        for (encoded,) in conn.execute(
            "SELECT usage FROM provider_calls WHERE turn_id=? AND usage IS NOT NULL",
            (turn_id(run_id, worker_turn),),
        ):
            usage = cast(dict[str, int], json.loads(encoded))
            for key, count in usage.items():
                result[key] = result.get(key, 0) + count
    return result or None


async def run(
    variant: str,
    language: Language,
    *,
    live: bool = False,
    project: str | None = None,
    max_replans: int = 3,
) -> list[Row]:
    """Run both architectures with the same fixture dialogue and a disposable journal."""
    script = None if live else ScriptedModel()
    model, writer = (
        configured(project) if script is None else (script, ScriptedWriter(script))
    )
    tools = SimulatedTools()
    services = ToolServices(research=tools, weather=tools)
    speaker: dict[str, object] = {"phase": "known", "speaker_id": "fixture-speaker"}
    dialogues = load(CORPUS, language)
    observations: list[Observation] = []
    with TemporaryDirectory(prefix="xupon-request-benchmark-") as folder:
        database = Database(Path(folder))
        initialize(database)
        run_id = uuid4().hex
        begin_run(database, run_id, run_id, "benchmark", variant)
        runtime = telemetry.Runtime(database, run_id)
        previous = telemetry.active()
        telemetry.activate(runtime)
        extensions = {LIGHT_PATH: tools.extension()}
        coordinator = (
            RouteCoordinator(model, extensions=extensions)
            if variant == "baseline"
            else RequestOrchestrator(
                model,
                max_replans=max_replans,
                journal=RequestJournal(database),
                extensions=extensions,
            )
        )
        answers = RoutedAnswers(coordinator, writer, services)
        try:
            for dialogue in dialogues:
                session = issue_id()
                now = time.time()
                with database.transaction() as conn:
                    conn.execute(
                        "INSERT INTO conversation_sessions VALUES (?,?,?)",
                        (session, now, now + 3600),
                    )
                history: list[HistoryItem] = []

                for case in dialogue:
                    text = case.sample.input
                    if script:
                        script.case = case
                    tools.turn(case)
                    ident = session + ":" + issue_id()
                    worker_turn = len(observations) + 1
                    intent_callbacks: list[str] = []
                    parts: list[str] = []
                    error = ""
                    with telemetry.in_turn(worker_turn):
                        started = time.monotonic()
                        try:
                            stream = answers.stream(
                                text,
                                history,
                                conversation_id=session,
                                turn_id=ident,
                                speaker=speaker,
                                on_intent=intent_callbacks.append,
                                original_message=text,
                            )
                            async with aclosing(stream) as replies:
                                async for item in replies:
                                    if isinstance(item, str):
                                        parts.append(item)
                        except Exception as exc:
                            error = type(exc).__name__
                        elapsed = (time.monotonic() - started) * 1000
                    intent, replans, status, waiting = inspected(database, ident)
                    interaction: Interaction = "none"
                    if status == "awaiting_user" and waiting == "confirm":
                        interaction = "confirm"
                    elif "clarify" in intent_callbacks:
                        interaction = "clarify"
                    observations.append(
                        Observation(
                            worker_turn,
                            tuple(tools.calls),
                            "".join(parts),
                            interaction,
                            intent if variant == "baseline" else intent or {},
                            replans,
                            status,
                            elapsed,
                            error,
                        )
                    )
                    history.extend(
                        (
                            {"role": "user", "text": text, "turn_id": ident},
                            {
                                "role": "model",
                                "text": case.sample.reply,
                                "turn_id": ident,
                            },
                        )
                    )
        finally:
            try:
                await answers.aclose()
            finally:
                runtime.close()
                telemetry.activate(previous)
        rows = []
        expected = (case for dialogue in dialogues for case in dialogue)
        for case, actual in zip(expected, observations, strict=True):
            rows.append(
                row(
                    case,
                    calls=actual.calls,
                    reply=actual.reply,
                    interaction=actual.interaction,
                    intent=actual.intent,
                    replans=actual.replans,
                    latency_ms=actual.latency_ms,
                    tokens=tokens(database, run_id, actual.worker_turn),
                    error=actual.error
                    or (
                        actual.status
                        if actual.status in {"failed", "cancelled"}
                        else ""
                    ),
                )
            )
    return rows


def main() -> None:
    """Run one reproducible paired evaluation and print its machine-readable report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--language", choices=("en", "pt", "both"), default="both")
    parser.add_argument("--max-replans", type=int, choices=range(4), default=3)
    parser.add_argument(
        "--live", action="store_true", help="Use configured language model accounts."
    )
    parser.add_argument("--project")
    args = parser.parse_args()
    languages: tuple[Language, ...] = (
        ("en", "pt") if args.language == "both" else (cast(Language, args.language),)
    )
    if args.live:
        root = Path(os.environ.get("XUPON_ROOT") or CHECKOUT).expanduser().resolve()
        os.chdir(root)
        select_existing(root)
    for language in languages:
        os.environ["XUPON_SPEECH_LANGUAGE"] = "pt-BR" if language == "pt" else "en-US"
        os.environ["XUPON_UI_LANGUAGE"] = "pt-BR" if language == "pt" else "en"
        paired = {
            variant: asyncio.run(
                run(
                    variant,
                    language,
                    live=args.live,
                    project=args.project,
                    max_replans=args.max_replans,
                )
            )
            for variant in ("baseline", "candidate")
        }
        print(
            json.dumps(
                {
                    "mode": "configured_models" if args.live else "synthetic",
                    "language": language,
                    "max_replans": args.max_replans,
                    "variants": {
                        variant: {
                            "summary": summarize(rows),
                            "turns": [result.json() for result in rows],
                        }
                        for variant, rows in paired.items()
                    },
                },
                ensure_ascii=False,
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
