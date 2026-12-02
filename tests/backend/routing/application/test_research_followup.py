"""Exercise public research requests across a spoken clarification."""

import json
from unittest.mock import AsyncMock, Mock

from tests.support.route_coordinator import RouteCoordinatorFixture
from xupon.conversation.routing.catalogue import tools_for
from xupon.conversation.routing.contracts import Clarification, RoutingError
from xupon.conversation.routing.decisions import (
    classification_request,
    evidence_json,
    tool_decision,
    validate_route_decision,
)
from xupon.conversation.tools import ToolCall, ToolServices


class ResearchFollowupTests(RouteCoordinatorFixture):
    """Observe the exact public query and the context available to the router."""

    def setUp(self):
        """Start each dialogue with a fresh recorder and an isolated session."""
        super().setUp()
        self.session = "session"
        self.search = AsyncMock(return_value={"text": "Public reviews.", "sources": []})

    async def turn(self, text, number, *, speaker="reader", enabled=True):
        """Collect one reply using a synthetic search engine and speaker."""
        services = ToolServices(research=Mock(search=self.search) if enabled else None)
        return [
            item
            async for item in self.app.stream(
                text,
                conversation_id=self.session,
                turn_id=number,
                speaker={"phase": "known", "speaker_id": speaker},
                services=services,
                writer=self.write,
            )
        ]

    async def test_search_retains_public_subject_when_classifier_omits_it(self):
        """Given a named game and a router that omits its optional topic,
        When the selector copies a public title and the listener asks about its ratings,
        Then the next routing record contains the verified title without the full request.

        Source: docs/engineering/intent-routing.md#web-search-queries
        """
        text = "No meu intervalo quero saber se o jogo Lunar Harbor é bom."
        self.choose(
            text,
            "research.web",
            ToolCall(
                "consultar_web",
                {
                    "consulta": "Lunar Harbor reviews",
                    "termos_exatos": ["Lunar Harbor", "Other game"],
                },
            ),
        )
        await self.turn(text, 1)
        self.choose(
            "E as notas dele?",
            "research.web",
            ToolCall(
                "consultar_web",
                {
                    "consulta": "Lunar Harbor notas",
                },
            ),
        )
        await self.turn("E as notas dele?", 2)
        _, context = self.router.inputs[-1]
        self.assertEqual(context[-1].get("subjects"), ["Lunar Harbor"])
        self.assertNotIn("intervalo", str(context))
        self.assertEqual(self.search.await_args.args, ("Lunar Harbor notas",))

    def test_search_accepts_a_resolved_title_without_marking_it_as_spoken(self):
        """Given a public game title recorded on a previous turn,
        When the classifier repeats that title among the quoted entities of a ratings follow-up,
        Then the search proceeds without recording a new quote and invented or private subjects fail validation.

        Source: docs/engineering/intent-routing.md#web-search-queries
        """
        paths = ("research.web",)
        _, schema = classification_request(paths)
        text = "Quero saber pelas notas se ele vale a pena."
        payload = {
            "steps": [
                {
                    "path": "research.web",
                    "text": text,
                    "entities": ["Lunar Harbor"],
                    "topic": {
                        "subject": "Lunar Harbor",
                        "detail": "Asked about ratings",
                    },
                }
            ]
        }
        for path, title in (
            ("research.web", "Lunar Harbor"),
            ("tools.calendar", "Lunar Harbor"),
            ("research.web", "Other Game"),
        ):
            context = ({"path": path, "subjects": [title]},)
            with self.subTest(path=path, title=title):
                if path == "research.web" and title == "Lunar Harbor":
                    (decision,) = validate_route_decision(
                        payload, schema, text, paths, context
                    )
                    self.assertEqual(
                        (decision.path, decision.text, decision.entities),
                        ("research.web", text, ()),
                    )
                    selection = json.loads(evidence_json(decision, "pt-BR", context))
                    self.assertEqual(
                        selection["resolved_public_subject"], "Lunar Harbor"
                    )
                    self.assertEqual(selection["utterance"], text)
                else:
                    with self.assertRaises(RoutingError):
                        validate_route_decision(payload, schema, text, paths, context)

    async def ask_about_game(self):
        """Pass the selector's proposal through the production clarification validator."""
        question = "Para Lunar Harbor, você quer ver os requisitos ou as reviews?"
        clarification = tool_decision(
            ToolCall(
                "clarify_consultar_web",
                {
                    "question": question,
                    "options": [
                        {"label": "requisitos", "consulta": "Lunar Harbor requisitos"},
                        {"label": "reviews", "consulta": "Lunar Harbor reviews"},
                        {"label": "segredo", "consulta": "Unspoken alternative"},
                        {"label": "review", "consulta": "Partial word"},
                    ],
                    "known_arguments": {"termos_exatos": ["Lunar Harbor"]},
                },
            ),
            tools_for("research.web"),
        )
        self.assertIsInstance(clarification, Clarification)
        text = "Pesquise Lunar Harbor."
        self.choose(text, "research.web", clarification)
        self.assertEqual(await self.turn(text, 1), [question])

    async def test_selected_search_option_resumes_with_title_and_dispatches_once(self):
        """Given a pending public search that offered reviews of a named game,
        When its speaker says the option with STT punctuation,
        Then its query executes once across retry and the next turn retains the title.

        Source: docs/engineering/intent-routing.md#web-search-queries
        """
        await self.ask_about_game()
        await self.turn("Reviews.", 2)
        await self.turn("Reviews.", 2)
        self.search.assert_awaited_once_with(
            "Lunar Harbor reviews", conversation_id=self.session
        )
        self.assertEqual(len(self.router.inputs), 1)
        self.assertEqual(len(self.router.selections), 1)
        self.choose("Obrigado!", "conversation.answer")
        await self.turn("Obrigado!", 3)
        self.assertEqual(self.router.inputs[-1][1][-1]["subjects"], ["Lunar Harbor"])

    async def test_only_the_offered_reply_from_its_speaker_resumes_enabled_search(self):
        """Given a search question offering reviews,
        When a reply declines, quotes part of an option, changes topic or crosses an owner or capability boundary,
        Then the pending choice never triggers a search.

        Source: docs/engineering/intent-routing.md#web-search-queries
        """
        for index, (text, path, speaker, enabled) in enumerate(
            (
                ("Não quero reviews.", "needs_context", "reader", True),
                ("review", "needs_context", "reader", True),
                ("segredo", "needs_context", "reader", True),
                ("Conte uma piada.", "conversation.answer", "reader", True),
                ("Reviews.", "needs_context", "other", True),
                ("Reviews.", "needs_context", "reader", False),
            )
        ):
            with self.subTest(text=text, speaker=speaker, enabled=enabled):
                self.session = f"session-{index}"
                await self.ask_about_game()
                selections = len(self.router.selections)
                self.choose(text, path)
                self.choose(text, path)
                await self.turn(text, 2, speaker=speaker, enabled=enabled)
                self.router.decisions.clear()
                self.search.assert_not_awaited()
                self.assertEqual(len(self.router.selections), selections)
