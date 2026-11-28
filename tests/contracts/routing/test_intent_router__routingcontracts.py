"""The LLM adapter exchanges read-only routing decisions using isolated Vertex HTTP requests."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import create_autospec, patch
from jsonschema import Draft202012Validator
from xupon.bootstrap.providers import ProviderSettings
from xupon.bootstrap.router import build_router
from xupon.conversation.routing.catalogue import (
    ROUTE_DESCRIPTIONS,
    tools_for,
    validate_call,
)
from xupon.conversation.routing.contracts import (
    IntentRouter,
    RouteStep,
    RoutingError,
    ToolSpec,
    validate_steps,
)
from xupon.conversation.tools import ToolCall


class RoutingContractsTests(unittest.TestCase):
    def test_source_alignment_preserves_negation_in_english_and_portuguese(
        self,
    ) -> None:
        """Given the public routing contract,
        When a step quotes an English or Portuguese negated request,
        Then source alignment preserves its negation.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_intent_router.py#L190-L198
        """
        for source, dropped in [
            ("don't turn on the light", "turn on the light"),
            ("não ligue a luz", "ligue a luz"),
            ("Como ligar o PC?", "ligar o PC"),
            ("turn it on?", "turn it"),
        ]:
            with self.subTest(source=source), self.assertRaises(RoutingError):
                validate_steps(source, [RouteStep("conversation.answer", dropped)], [])
        text = "Tell me about Paris"
        step = RouteStep("conversation.answer", text, entities=("Paris",))
        self.assertEqual(validate_steps(text, [step], []), (step,))

    def test_canonical_catalog_has_closed_json_objects_and_mcp_names(self) -> None:
        """Given the public routing contract,
        When tool descriptors are exported,
        Then argument schemas reject extra fields and names are valid for MCP.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_intent_router.py#L200-L216
        """
        for path in ROUTE_DESCRIPTIONS:
            for spec in tools_for(path):
                descriptor = spec.as_mcp()
                self.assertEqual(
                    set(descriptor), {"name", "description", "inputSchema"}
                )
                Draft202012Validator.check_schema(descriptor["inputSchema"])
                self.assertFalse(descriptor["inputSchema"]["additionalProperties"])
        result_schema = {
            "type": "object",
            "properties": {"on": {"type": "boolean"}},
            "required": ["on"],
        }
        extension = ToolSpec(
            "light", "Set room light", {"type": "object"}, result_schema
        )
        self.assertEqual(extension.as_mcp()["outputSchema"], result_schema)
        with self.assertRaisesRegex(ValueError, "object at the root"):
            ToolSpec(
                "light", "Set room light", {"type": "object"}, {"type": "boolean"}
            ).as_mcp()
        with self.assertRaises(RoutingError):
            validate_call(ToolCall("fake", {}), ())
        with self.assertRaises(RoutingError):
            validate_call(
                ToolCall(
                    "calendario",
                    {
                        "acao": "criar_lote",
                        "eventos": [{"data": "2026-11-26", "extra": 1}],
                    },
                ),
                tools_for("tools.calendar"),
            )

    def test_old_installations_receive_defaults_and_environment_wins(self) -> None:
        """Given the public routing contract,
        When an older installation loads provider settings,
        Then defaults apply and explicit environment values take precedence.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_intent_router.py#L218-L239
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "providers.json").write_text('{"llm":"gemini"}')
            self.assertEqual(
                ProviderSettings.load(path, {}).router_model, "gemini-3.5-flash-lite"
            )
            (path / "providers.json").write_text(
                '{"router":"local","router_model":"model-a"}'
            )
            settings = ProviderSettings.load(
                path,
                {"XUPON_ROUTER_PROVIDER": "gemini", "XUPON_ROUTER_MODEL": "model-b"},
            )
            self.assertEqual(
                (settings.router, settings.router_model), ("gemini", "model-b")
            )
            self.assertEqual(settings.llm, "gemini")
        with patch(
            "xupon.adapters.auth.google.credentials.get_google_auth",
            side_effect=AssertionError("credentials loaded"),
        ):
            with self.assertRaisesRegex(ValueError, "differ"):
                build_router(
                    "test-project",
                    settings=ProviderSettings(router_model="gemini-3.1-flash-lite"),
                )
            selected = []
            offline = create_autospec(IntentRouter, instance=True)

            def local(
                project: str | None, configuration: ProviderSettings
            ) -> IntentRouter:
                selected.append(
                    (project, configuration.router_model, configuration.llm)
                )
                return offline

            config = ProviderSettings(router="offline", router_model="classifier")
            self.assertIs(
                build_router(None, settings=config, factories={"offline": local}),
                offline,
            )
            self.assertEqual(selected, [(None, "classifier", "gemini")])
            with self.assertRaisesRegex(ValueError, "Unknown"):
                build_router(
                    "test-project", settings=ProviderSettings(router="unknown")
                )
