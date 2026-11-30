"""Check dashboard intent model discovery against synthetic provider metadata."""

import unittest
from unittest.mock import patch

import httpx

from xupon.adapters.intent_routing.openrouter import catalog as openrouter_catalog
from xupon.adapters.llm.kilo import catalog as kilo_catalog
from xupon.bootstrap.dashboard import model_catalog
from xupon.features.dashboard.settings import InputError

PARAMETERS = [
    "max_tokens",
    "response_format",
    "structured_outputs",
    "tools",
    "tool_choice",
]


def response(data: object) -> httpx.Response:
    """Return model metadata without contacting a provider."""
    return httpx.Response(
        200, json={"data": data}, request=httpx.Request("GET", "https://example.org")
    )


class ModelCatalogTests(unittest.TestCase):
    """Verify support filtering, status projection and credential boundaries."""

    def test_filters_openrouter_by_schema_tools_and_text(self) -> None:
        """Given a mixed list of public OpenRouter models,
        When the browser loads intent suggestions,
        Then only text models advertising both request formats appear.

        Source: docs/guides/providers.md#connect-groq-or-openrouter-for-intent
        """
        text = {"input_modalities": ["text"], "output_modalities": ["text"]}
        with patch(
            "httpx.get",
            return_value=response(
                [
                    {
                        "id": "example/complete:free",
                        "name": "Complete",
                        "architecture": text,
                        "supported_parameters": PARAMETERS,
                        "context_length": 131_072,
                    },
                    {
                        "id": "example/without_tools",
                        "architecture": text,
                        "supported_parameters": PARAMETERS[:3],
                    },
                    {
                        "id": "example/embeddings",
                        "architecture": {**text, "output_modalities": ["embeddings"]},
                        "supported_parameters": PARAMETERS,
                    },
                ]
            ),
        ) as request:
            self.assertEqual(
                model_catalog({"provider": "openrouter"}),
                {
                    "models": [
                        {
                            "id": "example/complete:free",
                            "name": "Complete",
                            "context_tokens": 131_072,
                            "free": True,
                        }
                    ]
                },
            )
        self.assertEqual(request.call_args.args, (openrouter_catalog.URL,))
        self.assertNotIn("headers", request.call_args.kwargs)

    def test_requires_explicit_forced_function_calls(self) -> None:
        """Given separate endpoints for classification and tool selection,
        When the user chooses an OpenRouter model,
        Then its endpoint metadata must support JSON Schema and required tool choice.

        Source: docs/guides/providers.md#connect-groq-or-openrouter-for-intent
        """
        schema = {"supported_parameters": PARAMETERS[:3]}
        tools = {"supported_parameters": ["max_tokens", "tools", "tool_choice"]}
        for required in (True, False):
            with (
                self.subTest(required=required),
                patch(
                    "httpx.get",
                    return_value=response(
                        {
                            "endpoints": [
                                schema,
                                {
                                    **tools,
                                    "supports_tool_choice": {
                                        "auto": True,
                                        "required": required,
                                    },
                                },
                            ],
                        }
                    ),
                ) as request,
            ):
                self.assertEqual(
                    model_catalog(
                        {"provider": "openrouter", "model": "example/model:free"}
                    ),
                    {"compatible": required},
                )
                request.assert_called_once_with(
                    f"{openrouter_catalog.URL}/example/model:free/endpoints", timeout=4
                )

    def test_limits_groq_suggestions_to_active_documented_models(self) -> None:
        """Given a Groq account with active and inactive model IDs,
        When the browser loads model suggestions,
        Then the server uses the key and lists active models supporting intent requests.

        Source: docs/guides/providers.md#connect-groq-or-openrouter-for-intent
        """
        with (
            patch.dict("os.environ", {"GROQ_API_KEY": "fixture-groq-key"}),
            patch(
                "httpx.get",
                return_value=response(
                    [
                        {"id": "openai/gpt-oss-20b", "active": False},
                        {"id": "openai/gpt-oss-120b", "active": True},
                        {"id": "whisper-large-v3", "active": True},
                    ]
                ),
            ) as request,
        ):
            self.assertEqual(
                model_catalog({"provider": "groq"}),
                {
                    "models": [
                        {
                            "id": "openai/gpt-oss-120b",
                            "name": "GPT-OSS 120B",
                            "context_tokens": 131_072,
                            "parameters": 116_800_000_000,
                        }
                    ]
                },
            )
            self.assertEqual(
                request.call_args.kwargs["headers"],
                {"Authorization": "Bearer fixture-groq-key"},
            )

    def test_rejects_invalid_ids_and_reports_unavailable_catalogs(self) -> None:
        """Given an unsafe model identifier or a provider connection failure,
        When the browser requests catalog data,
        Then the query returns a stable error and unsafe identifiers reach no provider.

        Source: docs/guides/providers.md#connect-groq-or-openrouter-for-intent
        """
        with patch(
            "httpx.get", side_effect=httpx.ConnectError("private details")
        ) as request:
            with self.assertRaisesRegex(InputError, "^invalid_filter$"):
                model_catalog({"provider": "openrouter", "model": "../unsafe"})
            with self.assertRaisesRegex(InputError, "^invalid_filter$"):
                model_catalog({"provider": "groq", "capability": "writer"})
            request.assert_not_called()
            with self.assertRaisesRegex(InputError, "^model_catalog_unavailable$"):
                model_catalog({"provider": "openrouter"})

    def test_kilo_filters_models_by_role_from_one_public_catalog(self) -> None:
        """Given text and audio models in the Kilo public catalog,
        When the dashboard loads reply and intent suggestions,
        Then only intent requires tool and schema support, and free labels and token limits are retained.

        Source: docs/guides/providers.md#choose-an-intent-or-reply-model
        """
        text = {"input_modalities": ["text"], "output_modalities": ["text"]}
        rows = [
            {"id": "example/writer", "architecture": text, "context_length": 32_000},
            {
                "id": "example/assistant:free",
                "architecture": text,
                "supported_parameters": PARAMETERS,
                "isFree": True,
            },
            {
                "id": "example/speech",
                "architecture": {**text, "output_modalities": ["audio"]},
                "supported_parameters": PARAMETERS,
            },
        ]
        kilo_catalog._catalog.cache_clear()
        self.addCleanup(kilo_catalog._catalog.cache_clear)
        available = {
            "id": "example/assistant:free",
            "name": "example/assistant:free",
            "free": True,
        }
        writer = {
            "id": "example/writer",
            "name": "example/writer",
            "context_tokens": 32_000,
        }
        with (
            patch.object(kilo_catalog, "monotonic", return_value=600),
            patch("httpx.get", return_value=response(rows)) as request,
        ):
            self.assertEqual(
                model_catalog({"provider": "kilo", "capability": "writer"}),
                {"models": [available, writer]},
            )
            self.assertEqual(
                model_catalog({"provider": "kilo", "capability": "intent"}),
                {"models": [available]},
            )
            request.assert_called_once_with(kilo_catalog.URL, timeout=4)
