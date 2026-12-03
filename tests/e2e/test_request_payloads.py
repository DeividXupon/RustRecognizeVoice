"""Exercise the packaged dashboard endpoint for one protected flowchart checkpoint."""

import asyncio
import json
from http.client import HTTPConnection

from tests.support.terminal import Terminal
from tests.support.terminal_flow import TerminalJourney
from xupon.conversation.requests.checkpoints import Checkpoints
from xupon.conversation.requests.contracts import (
    ContextResolution,
    Input,
    Reference,
    RequestContext,
    StructuredIntent,
)
from xupon.storage import telemetry
from xupon.storage.database import Database
from xupon.storage.lifecycle import begin_run
from xupon.storage.requests import RequestJournal


def read(path: str) -> tuple[int, dict[str, object]]:
    """Fetch one response from the packaged server on the Xupon host."""
    browser = HTTPConnection("127.0.0.1", 8765, timeout=3)
    try:
        browser.request("GET", path)
        response = browser.getresponse()
        return response.status, json.loads(response.read())
    finally:
        browser.close()


def navigation_status(path: str) -> int:
    """Send the fetch metadata used when the dashboard's IP changes to loopback."""
    browser = HTTPConnection("127.0.0.1", 8765, timeout=3)
    try:
        browser.request(
            "GET",
            path,
            headers={
                "Sec-Fetch-Site": "cross-site",
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Dest": "document",
            },
        )
        return browser.getresponse().status
    finally:
        browser.close()


CONTEXT = ContextResolution(
    "Qual a nota dele?",
    "Qual a nota do Minecraft?",
    (Reference("dele", "Minecraft", "conversation_history", "prior-turn"),),
    current_topic="Minecraft",
    history_ids=("prior-turn",),
)
INTENT = StructuredIntent(
    request=CONTEXT.resolved_message,
    goal="Conhecer a avaliação geral do Minecraft",
    intent="information_retrieval",
    explicit_requirements=("Informar a nota do Minecraft",),
    entities={"game": "Minecraft", "metric": "review_score"},
    constraints=(),
    preferences=(),
    implicit_inferences=(),
)


class RequestPayloadJourney(TerminalJourney):
    """Drive the HTTP projection and payload read using a synthetic journal."""

    async def record_request(self) -> None:
        """Write semantic outputs and a nested policy through the production journal."""
        database = Database(self.root)
        begin_run(database, "fixture-flow", "fixture-flow", "fixture", "streaming")
        runtime = telemetry.Runtime(database, "fixture-flow")
        telemetry.activate(runtime)
        try:
            journal = RequestJournal(database)
            item = Input(CONTEXT.original_message, CONTEXT.original_message)
            context = RequestContext("fixture-request", [item], 1)
            checkpoints = Checkpoints(journal, context)
            with telemetry.in_turn(1):
                await journal.create(
                    "fixture-request",
                    session_id=None,
                    owner="",
                    original_message=item.message,
                    max_replans=1,
                )
                await checkpoints.transition("contextualizing")
                await checkpoints.record("resolved_context", CONTEXT.json())
                await checkpoints.transition("understanding")
                await checkpoints.record("structured_intent", INTENT.json())
                await checkpoints.transition("deciding")
                await journal.record(
                    "fixture-request",
                    "policy",
                    status="deciding",
                    iteration=1,
                    payload={
                        "decision": "execute_tool",
                        "actions": [{"tool": "calendar", "arguments": {"month": 7}}],
                        "signed_token": "synthetic-proof",
                    },
                )
                await checkpoints.transition("executing")
        finally:
            telemetry.activate(None)
            runtime.close()

    def test_request_step_json(self) -> None:
        """Given a packaged dashboard and a recorded request with semantic and policy stages,
        When the browser requests a stage's JSON,
        Then it receives that stage's structured payload during the active context.

        Source: docs/engineering/frontend-worker.md#local-web-dashboard
        """
        with Terminal(
            [self.binary, "--python", str(self.voice_python())],
            self.env,
            self.artifacts,
        ) as term:
            term.shows("Enter send")
            asyncio.run(self.record_request())
            self.assertEqual(navigation_status("/"), 200)
            status, turn = read("/api/turns/fixture-flow%3A1")
            self.assertEqual(status, 200)
            self.assertIs(turn.get("request_payloads_local"), True)
            request = turn.get("request")
            assert isinstance(request, dict)
            for stage, expected in (
                ("resolved_context", CONTEXT.json()),
                ("structured_intent", INTENT.json()),
            ):
                with self.subTest(stage=stage):
                    event = next(
                        row for row in request["events"] if row["stage"] == stage
                    )
                    self.assertIs(event.get("has_payload"), True)
                    self.assertNotIn("payload", event)
                    self.assertEqual(
                        read(
                            f"/api/request-events/{event['id']}?turn_id=fixture-flow%3A1"
                        ),
                        (200, {"payload": json.loads(json.dumps(expected))}),
                    )
            step = next(
                event for event in request["events"] if event["stage"] == "policy"
            )
            self.assertIs(step.get("has_payload"), True)
            self.assertNotIn("payload", step)
            path = f"/api/request-events/{step['id']}?turn_id="
            self.assertEqual(navigation_status(path + "fixture-flow%3A1"), 403)
            self.assertEqual(
                read(path + "fixture-flow%3A1"),
                (
                    200,
                    {
                        "payload": {
                            "decision": "execute_tool",
                            "actions": [
                                {"tool": "calendar", "arguments": {"month": 7}},
                            ],
                        }
                    },
                ),
            )
            self.assertEqual(read(path + "fixture-flow%3A2"), (200, {"payload": None}))
            execution = next(
                event for event in request["events"] if event["stage"] == "executing"
            )
            self.assertIs(execution.get("has_payload"), True)
            self.assertEqual(
                read(f"/api/request-events/{execution['id']}?turn_id=fixture-flow%3A1"),
                (200, {"payload": {"replan_count": 0, "max_replans": 1}}),
            )
            with Database(self.root).transaction() as conn:
                conn.execute(
                    "UPDATE requests SET content_expires_at=0 WHERE id=?",
                    ("fixture-request",),
                )
            self.assertEqual(read(path + "fixture-flow%3A1"), (200, {"payload": None}))
            term.key(b"\x1b")
            term.shows("/ to type")
            term.quit()
