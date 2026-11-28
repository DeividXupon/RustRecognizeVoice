"""Behavior tests for research routing."""

import asyncio
import json
import unittest
from xupon.conversation.ports import AnswerError
from xupon.adapters.research.opencode.client import ResearchError
from tests.support.streams import BytesStream
from tests.support.tool_stream import event, tool_call, backend, connection


class ResearchRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_failure_is_reported_safely_without_unverified_model_fallback(
        self,
    ) -> None:
        """Given a synthetic writer and research provider,
        When search fails,
        Then the system reports a safe error without inventing an unverified answer.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_routing.py#L179-L194
        """
        for error, expected in [
            (ResearchError("OpenCode indisponível."), "OpenCode indisponível."),
            (
                RuntimeError("private-token=do-not-expose"),
                "Não foi possível concluir a pesquisa na internet. Tente novamente.",
            ),
        ]:
            with self.subTest(error=type(error).__name__):
                research = backend()
                research.search.side_effect = error
                async with connection(
                    [
                        event([tool_call()]),
                        event([{"text": "Não consegui consultar agora."}]),
                    ],
                    research,
                ) as (api, requests, _):
                    result = [item async for item in api.stream("Pesquise.")]
                self.assertEqual(result[1]["phase"], "error")
                self.assertEqual(result[1]["message"], expected)
                self.assertEqual(result[1]["sources"], [])
                self.assertEqual(
                    result[-1],
                    "Não consegui concluir a pesquisa na internet agora. Tente novamente mais tarde.",
                )
                self.assertEqual(len(requests), 1)
                self.assertNotIn(
                    "private-token", json.dumps(result) + json.dumps(requests)
                )

    async def test_second_model_request_cannot_start_another_search(self) -> None:
        """Given a synthetic writer and research provider,
        When the final writer request proposes another search,
        Then no second search starts.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_routing.py#L196-L203
        """
        research = backend()
        async with connection(
            [event([tool_call()]), event([tool_call("pesquisa adicional")])], research
        ) as (api, requests, _):
            with self.assertRaisesRegex(AnswerError, "outra ferramenta"):
                _ = [item async for item in api.stream("Pesquise.")]
        research.search.assert_awaited_once()
        self.assertEqual(len(requests), 2)
        self.assertEqual(
            requests[1]["toolConfig"]["functionCallingConfig"]["mode"], "ANY"
        )

    async def test_cancelling_search_cancels_backend_and_emits_no_late_results(
        self,
    ) -> None:
        """Given a synthetic writer and research provider,
        When the user cancels an active lookup,
        Then the backend is cancelled and no late result is emitted.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_routing.py#L205-L228
        """
        research = backend()
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def search(query):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        research.search.side_effect = search
        seen = []
        async with connection([event([tool_call()])], research) as (
            api,
            requests,
            streams,
        ):

            async def consume():
                async for item in api.stream("Pesquise."):
                    seen.append(item)

            task = asyncio.create_task(consume())
            await asyncio.wait_for(started.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await asyncio.wait_for(cancelled.wait(), 1)
        self.assertEqual([item["phase"] for item in seen], ["searching"])
        self.assertEqual(len(requests), 1)
        self.assertTrue(streams[0].closed)

    async def test_cancelling_route_before_end_closes_stream_without_executing_tool(
        self,
    ) -> None:
        """Given a synthetic writer and research provider,
        When routing is cancelled before the tool call completes,
        Then the stream closes without execution.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_routing.py#L230-L243
        """
        research = backend()
        pending = BytesStream([event([tool_call()], None)], asyncio.Event())
        async with connection([pending], research) as (api, requests, _):
            stream = api.stream("Pesquise.")
            task = asyncio.create_task(anext(stream))
            await asyncio.wait_for(pending.waiting.wait(), 1)
            self.assertFalse(task.done())
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(pending.closed)
        research.search.assert_not_awaited()
        self.assertEqual(len(requests), 1)

    async def test_final_response_remains_incremental_and_requires_nonempty_text(
        self,
    ) -> None:
        """Given a synthetic writer and research provider,
        When the final writer streams its answer,
        Then text arrives incrementally and an empty final response is rejected.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_routing.py#L245-L257
        """
        research = backend()
        final = BytesStream(
            [event([{"text": "Primeira parte. "}], None)], asyncio.Event()
        )
        async with connection([event([tool_call()]), final], research) as (api, _, _):
            stream = api.stream("Pesquise.")
            self.assertEqual((await anext(stream))["phase"], "searching")
            self.assertEqual((await anext(stream))["phase"], "done")
            self.assertEqual(await anext(stream), "Primeira parte. ")
            await stream.aclose()
            self.assertTrue(final.closed)
        async with connection(
            [event([tool_call()]), event([{"text": "interno", "thought": True}])],
            research,
        ) as (api, _, _):
            with self.assertRaisesRegex(AnswerError, "após a ferramenta"):
                _ = [item async for item in api.stream("Pesquise.")]

    async def test_research_lifetime_is_closed_only_when_owned(self) -> None:
        """Given a synthetic writer and research provider,
        When the client closes,
        Then only research services owned by that client are closed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_routing.py#L259-L266
        """
        for owns_research in [False, True]:
            with self.subTest(owns_research=owns_research):
                research = backend()
                async with connection([], research) as (api, _, _):
                    api._owns_research = owns_research
                    await api.aclose()
                self.assertEqual(research.aclose.await_count, int(owns_research))
