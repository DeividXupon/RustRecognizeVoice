"""Behavior tests for opencode free chain."""

import asyncio
import json
import tempfile
import time
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
import httpx
from xupon.adapters.research.opencode.client import (
    MODEL,
    OpenCodeResearch,
    ResearchError,
    free_models,
    load_settings,
    research_result,
    server_config,
)


def model(ident, price=0, **fields):
    return dict(
        id=ident,
        providerID="opencode",
        status="active",
        cost={"input": price, "output": price, "cache": {"read": 0, "write": 0}},
        capabilities={
            "toolcall": True,
            "input": {"text": True},
            "output": {"text": True},
        },
        **fields,
    )


def catalog(*ids):
    models = {ident: model(ident) for ident in ids}
    models[MODEL.split("/")[1]] = model(MODEL.split("/")[1], 0.1)
    return {
        "providers": [
            {"id": "opencode", "key": "never-log-this-key", "models": models}
        ],
        "default": {"opencode": MODEL.split("/")[1]},
    }


def reply(ident, error=False):
    return {
        "info": {
            "providerID": "opencode",
            "modelID": ident,
            **({"error": {"message": "private upstream"}} if error else {}),
        },
        "parts": [{"type": "text", "text": "Fonte: https://ratatui.rs/"}],
    }


def evidence():
    return [
        {
            "parts": [
                {
                    "type": "tool",
                    "tool": "websearch",
                    "state": {
                        "status": "completed",
                        "input": {"query": "Ratatui"},
                        "output": "https://ratatui.rs/",
                    },
                }
            ]
        }
    ]


class FreeCatalogTests(unittest.TestCase):
    def test_zero_cost_and_tools_are_required_without_guessing_by_name(self) -> None:
        """Given a research model catalog,
        When models advertise names, pricing and tool support,
        Then only verified zero-cost models with tools qualify.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_free_chain.py#L41-L63
        """
        data = catalog("big-pickle", "z-free", "a-free")
        models = data["providers"][0]["models"]
        bad = {
            "paid-free": lambda item: item["cost"].update(output=0.01),
            "cache-paid": lambda item: item["cost"]["cache"].update(write=0.01),
            "unknown-price": lambda item: item.pop("cost"),
            "missing-output": lambda item: item["cost"].pop("output"),
            "boolean-price": lambda item: item["cost"].update(input=False),
            "string-price": lambda item: item["cost"].update(input="0"),
            "unknown-tier": lambda item: item["cost"].update(tier=None),
            "paid-tier": lambda item: item["cost"].update(tier={"input": 1}),
            "not-tools": lambda item: item["capabilities"].update(toolcall=False),
            "no-text": lambda item: item["capabilities"]["output"].update(text=False),
            "deprecated-free": lambda item: item.update(status="deprecated"),
            "other-provider": lambda item: item.update(providerID="other"),
        }
        for ident, change in bad.items():
            candidate = model(ident)
            change(candidate)
            models[ident] = candidate
        self.assertEqual(
            free_models(data),
            ["opencode/a-free", "opencode/big-pickle", "opencode/z-free"],
        )
        self.assertNotIn("never-log", repr(free_models(data)))

    def test_catalog_must_identify_exact_provider_and_consistent_model_ids(
        self,
    ) -> None:
        """Given a research model catalog,
        When provider or model identifiers conflict,
        Then ambiguous entries are rejected.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_free_chain.py#L65-L71
        """
        for value in (
            None,
            [],
            {},
            {"providers": []},
            {"providers": [{"id": "other", "models": {}}]},
        ):
            with self.subTest(value=value), self.assertRaises(ResearchError):
                free_models(value)
        data = catalog("real")
        data["providers"][0]["models"]["real"]["id"] = "other"
        self.assertEqual(free_models(data), [])

    def test_auxiliary_agents_and_automatic_compaction_cannot_call_paid_models(
        self,
    ) -> None:
        """Given a research model catalog,
        When the research service enables auxiliary behavior,
        Then agents and compaction cannot invoke paid models implicitly.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_free_chain.py#L73-L77
        """
        config = server_config(load_settings())
        for name in ("title", "summary", "compaction"):
            self.assertTrue(config["agent"][name]["disable"])
        self.assertEqual(config["compaction"], {"auto": False, "prune": False})

    def test_new_settings_are_bounded_and_paid_fallback_remains_explicit(self) -> None:
        """Given a research model catalog,
        When model-chain limits and fallback are configured,
        Then values are bounded and paid fallback requires explicit selection.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_free_chain.py#L79-L86
        """
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "research.json"
            for invalid in (
                {"prefer_free": "yes"},
                {"free_attempt_seconds": 0},
                {"fallback_reserve_seconds": 500},
                {"model": "opencode/other-paid"},
            ):
                path.write_text(json.dumps(invalid))
                with self.subTest(invalid=invalid), self.assertRaises(ResearchError):
                    load_settings(path)

    def test_malformed_model_response_and_tool_shapes_are_retryable_public_errors(
        self,
    ) -> None:
        """Given a research model catalog,
        When a model returns a malformed reply or tool record,
        Then the attempt produces a retryable public error.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_free_chain.py#L88-L98
        """
        valid = reply(MODEL.split("/")[1])
        for malformed in (
            None,
            [],
            {"info": []},
            {"info": valid["info"], "parts": None},
            {"info": valid["info"], "parts": [None]},
        ):
            with self.subTest(reply=malformed), self.assertRaises(ResearchError):
                research_result(malformed, evidence())
        for malformed in (
            [None],
            [{"parts": None}],
            [{"parts": [None]}],
            [{"parts": [{"type": "tool", "state": None}]}],
            [{"parts": [{"type": "tool", "state": {"input": None}}]}],
        ):
            with self.subTest(messages=malformed), self.assertRaises(ResearchError):
                research_result(valid, malformed)


class FreeChainTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.api = OpenCodeResearch({**load_settings(), "enabled": True})
        self.api._ready.set()
        self.api._url = "http://127.0.0.1:12345"
        self.api._process = Mock()
        self.api._process.poll.return_value = None
        self.api.start = Mock(return_value=self.api)
        self.data = catalog("a-free", "b-free")
        self.requests, self.prompts, self.sessions = [], [], {}
        self.behavior = {}
        self.real_client = httpx.AsyncClient

    async def respond(self, request):
        self.requests.append(request)
        path = request.url.path
        if path == "/config/providers":
            return httpx.Response(200, json=self.data)
        if path == "/session":
            ident = json.loads(request.content)["model"]["id"]
            session = f"ses_attempt{len(self.sessions)}"
            self.sessions[session] = ident
            return httpx.Response(200, json={"id": session})
        if path.endswith("/message"):
            session = path.split("/")[2]
            ident = self.sessions[session]
            behavior = self.behavior.get(ident)
            if request.method == "POST":
                body = json.loads(request.content)
                self.prompts.append(body["model"]["modelID"])
                self.assertEqual(body["model"]["modelID"], ident)
                if behavior == "stall":
                    await asyncio.Event().wait()
                if behavior == "wrong-model":
                    return httpx.Response(200, json=reply(MODEL.split("/")[1]))
                return httpx.Response(200, json=reply(ident, error=behavior == "error"))
            return httpx.Response(
                200, json=[] if behavior == "no-sources" else evidence()
            )
        if path == "/session/status":
            return httpx.Response(200, json={})
        return httpx.Response(200, json=True)

    def clients(self, handler=None):
        transport = httpx.MockTransport(handler or self.respond)
        return patch(
            "xupon.adapters.research.opencode.client.httpx.AsyncClient",
            side_effect=lambda **kw: self.real_client(transport=transport, **kw),
        )

    def assert_cleaned(self):
        for session in self.sessions:
            calls = [(request.method, request.url.path) for request in self.requests]
            self.assertIn(("POST", f"/session/{session}/abort"), calls)
            self.assertIn(("DELETE", f"/session/{session}"), calls)

    async def test_first_working_free_model_stops_chain_without_paid_call(self) -> None:
        """Given a research request with a configured model chain,
        When a free model succeeds,
        Then the chain stops without a paid request.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_free_chain.py#L153-L163
        """
        self.behavior["a-free"] = "error"
        with self.clients():
            result = await self.api.search("Documentação Ratatui")
        self.assertEqual(self.prompts, ["a-free", "b-free"])
        self.assertEqual(result["model"], "opencode/b-free")
        self.assertTrue(result["free_model"])
        self.assertEqual(
            [a["status"] for a in result["attempts"]], ["unavailable", "success"]
        )
        self.assertNotIn("private upstream", repr(result))
        self.assertNotIn("never-log-this-key", repr(result))
        self.assert_cleaned()

    async def test_every_free_model_fails_before_configured_fallback(self) -> None:
        """Given a research request with a configured model chain,
        When all eligible free models fail,
        Then the configured fallback runs after the free attempts.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_free_chain.py#L165-L173
        """
        self.behavior.update({"a-free": "no-sources", "b-free": "wrong-model"})
        with self.clients():
            result = await self.api.search("Ratatui")
        self.assertEqual(self.prompts, ["a-free", "b-free", MODEL.split("/")[1]])
        self.assertEqual(result["model"], MODEL)
        self.assertFalse(result["free_model"])
        self.assertEqual(len(result["attempts"]), 3)
        self.assert_cleaned()

    async def test_catalog_failure_uses_explicit_reserve_and_reports_missing_discovery(
        self,
    ) -> None:
        """Given a research request with a configured model chain,
        When discovery fails with an explicit reserve,
        Then the reserve is used and discovery failure is reported.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_free_chain.py#L175-L181
        """
        self.data = {"error": "private catalog detail"}
        with self.clients():
            result = await self.api.search("Ratatui")
        self.assertEqual(self.prompts, [MODEL.split("/")[1]])
        self.assertTrue(result["catalog_issue"])
        self.assertNotIn("private", result["catalog_issue"])

    async def test_disabling_free_preference_skips_discovery(self) -> None:
        """Given a research request with a configured model chain,
        When free preference is disabled,
        Then catalog discovery is skipped.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_free_chain.py#L183-L189
        """
        self.api.settings["prefer_free"] = False
        with self.clients():
            result = await self.api.search("Ratatui")
        self.assertEqual(self.prompts, [MODEL.split("/")[1]])
        self.assertFalse(result["free_model"])
        self.assertFalse(any(r.url.path == "/config/providers" for r in self.requests))

    async def test_timeout_frees_session_and_preserves_fallback_budget(self) -> None:
        """Given a research request with a configured model chain,
        When a model attempt times out,
        Then its session is cleaned up and fallback retains time to run.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_free_chain.py#L191-L201
        """
        self.data = catalog("a-free")
        self.api.settings.update(
            timeout_seconds=0.4, fallback_reserve_seconds=0.2, free_attempt_seconds=0.1
        )
        self.behavior["a-free"] = "stall"
        start = time.monotonic()
        with self.clients():
            result = await self.api.search("Ratatui")
        self.assertEqual(self.prompts, ["a-free", MODEL.split("/")[1]])
        self.assertEqual(result["attempts"][0]["status"], "timeout")
        self.assertLess(time.monotonic() - start, 0.4)
        self.assert_cleaned()

    async def test_cancellation_cleans_current_attempt_and_never_advances_to_next(
        self,
    ) -> None:
        """Given a research request with a configured model chain,
        When the request is cancelled,
        Then the current attempt is cleaned up without starting the next model.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_free_chain.py#L203-L214
        """
        self.behavior["a-free"] = "stall"
        with self.clients():
            task = asyncio.create_task(self.api.search("Ratatui"))
            async with asyncio.timeout(1):
                while not self.prompts:
                    await asyncio.sleep(0.005)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(self.prompts, ["a-free"])
        self.assert_cleaned()

    async def test_no_sources_never_counts_as_success_and_failure_retains_attempts(
        self,
    ) -> None:
        """Given a research request with a configured model chain,
        When a reply has no sources,
        Then it cannot succeed and the failure retains attempted models.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_free_chain.py#L216-L222
        """
        self.behavior = {
            ident: "no-sources" for ident in ("a-free", "b-free", MODEL.split("/")[1])
        }
        with self.clients(), self.assertRaises(ResearchError) as error:
            await self.api.search("Ratatui")
        self.assertEqual(len(error.exception.attempts), 3)
        self.assertTrue(
            all(a["status"] == "unavailable" for a in error.exception.attempts)
        )
        self.assert_cleaned()

    async def test_ten_free_models_share_budget_and_all_are_tried_once(self) -> None:
        """Given a research request with a configured model chain,
        When ten free candidates are eligible,
        Then each gets one attempt within the shared budget.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_free_chain.py#L224-L241
        """
        ids = [f"free-{number}" for number in range(10)]
        self.data = catalog(*ids)
        self.behavior = {ident: "error" for ident in ids}
        budgets = []
        attempt = self.api._attempt

        async def measured(client, query, chosen, budget):
            budgets.append((chosen, budget))
            return await attempt(client, query, chosen, budget)

        self.api._attempt = measured
        with self.clients():
            result = await self.api.search("Ratatui")
        self.assertEqual(self.prompts, ids + [MODEL.split("/")[1]])
        self.assertLessEqual(budgets[0][1], 9)
        self.assertTrue(all(budget <= 18 for _, budget in budgets[:-1]))
        self.assertGreater(budgets[-1][1], 30)
        self.assertEqual(len(result["attempts"]), 11)
        self.assert_cleaned()
