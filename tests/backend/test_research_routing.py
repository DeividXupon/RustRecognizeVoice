import asyncio
from contextlib import asynccontextmanager
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

import httpx

from xupon.conversation.ports import AnswerError
from xupon.adapters.weather.open_meteo.forecast import OpenMeteo
from xupon.features.calendar.service import CalendarService
from xupon.adapters.research.opencode.client import ResearchError
from xupon.conversation.tool_dispatch import FUNCTION
from xupon.adapters.llm.gemini.streaming import GoogleStreamingAnswers
from test_streaming import BytesStream


def event(parts, finish="STOP"):
    candidate = {"content": {"role": "model", "parts": parts}}
    if finish is not None:
        candidate["finishReason"] = finish
    return ("data: " + json.dumps({"candidates": [candidate]}, ensure_ascii=False) + "\n\n").encode()


def tool_call(query="previsão do tempo em São Paulo amanhã", **fields):
    return {"functionCall": {"name": FUNCTION, "args": {"consulta": query}, **fields}}


def backend():
    return SimpleNamespace(
        search=AsyncMock(return_value={
            "text": "Há previsão de chuva.",
            "sources": [{"title": "Previsão", "url": "https://example.org/previsao"}],
        }),
        aclose=AsyncMock(),
    )


@asynccontextmanager
async def connection(responses, research):
    requests, streams = [], []

    async def handle(request):
        requests.append(json.loads(request.content))
        index = len(requests) - 1
        if index >= len(responses):
            raise AssertionError("Requisição Gemini inesperada")
        response = responses[index]
        stream = response if isinstance(response, BytesStream) else BytesStream([response])
        streams.append(stream)
        return httpx.Response(200, stream=stream)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        api = GoogleStreamingAnswers(
            "xupon-test-project", auth=Mock(token=AsyncMock(return_value="test-token")),
            client=client, research=research, weather=OpenMeteo(), calendar=CalendarService(),
        )
        yield api, requests, streams


class ResearchRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_research_gets_conversation_id_without_sending_it_to_gemini(self):
        research = backend()
        conversation_id = "a" * 32
        responses = [event([tool_call("Consulta pública")]), event([{"text": "Resposta."}])]
        history = [{"role": "user", "text": "Detalhe privado da conversa."}]
        async with connection(responses, research) as (api, requests, _):
            result = [item async for item in api.stream("Pesquise.", history,
                                                       conversation_id=conversation_id)]
        research.search.assert_awaited_once_with("Consulta pública", conversation_id=conversation_id)
        self.assertEqual(result[-1], "Resposta.")
        self.assertNotIn(conversation_id, json.dumps(requests))
        self.assertNotIn("Detalhe privado", str(research.search.call_args))

    async def test_model_selection_is_visible_but_not_sent_as_answer_context(self):
        for free, model, issue in ((True, "opencode/big-pickle", ""),
                                   (False, "opencode/glm-5.3-flash", "Catálogo indisponível")):
            with self.subTest(free=free):
                research = backend()
                research.search.return_value.update(
                    model=model, free_model=free, catalog_issue=issue,
                    attempts=[{"model": "opencode/first-free", "status": "unavailable"},
                              {"model": model, "status": "success"}])
                async with connection([event([tool_call()]), event([{"text": "Resposta."}])], research) as (api, requests, _):
                    result = [item async for item in api.stream("Pesquise.")]
                message = result[1]["message"]
                self.assertIn(model, message)
                self.assertIn("gratuito" if free else "reserva", message)
                self.assertIn("2 tentativas", message)
                self.assertEqual("catálogo gratuito indisponível" in message, bool(issue))
                response = requests[1]["contents"][-1]["parts"][0]["functionResponse"]["response"]
                self.assertEqual(set(response), {"text", "sources"})

    async def test_direct_answer_uses_one_gemini_request_and_no_research(self):
        research = backend()
        response = event([{"text": "Raciocínio interno", "thought": True}], None)
        response += event([{"text": "[normal] A capital "}], None)
        response += event([{"text": "é Brasília."}])
        async with connection([response], research) as (api, requests, streams):
            result = [item async for item in api.stream("Qual é a capital do Brasil?")]
        self.assertEqual(result, ["[normal] A capital ", "é Brasília."])
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["toolConfig"]["functionCallingConfig"]["mode"], "ANY")
        self.assertEqual(requests[0]["tools"][0]["functionDeclarations"][0]["name"], FUNCTION)
        research.search.assert_not_awaited()
        self.assertTrue(streams[0].closed)

    async def test_research_receives_only_query_and_gemini_retains_context_and_signatures(self):
        research = backend()
        query = "previsão do tempo em São Paulo amanhã"
        signature = "opaque-thought-signature"
        part = {**tool_call("  " + query + "  ", id="request-123"), "thoughtSignature": signature}
        parts = [{"text": "Prefácio que não deve ser falado."}, part]
        history = [
            {"role": "user", "text": "Contexto privado que não deve ir ao OpenCode."},
            {"role": "model", "text": "Falamos sobre São Paulo."},
        ]
        async with connection([event(parts), event([{"text": "Leve um guarda-chuva."}])], research) as (api, requests, _):
            result = [item async for item in api.stream("E amanhã?", history)]
        self.assertEqual([item["phase"] for item in result if isinstance(item, dict)], ["searching", "done"])
        self.assertEqual([item for item in result if isinstance(item, str)], ["Leve um guarda-chuva."])
        research.search.assert_awaited_once_with(query)
        self.assertEqual(len(requests), 2)
        final_request = requests[1]
        self.assertEqual(final_request["toolConfig"]["functionCallingConfig"]["mode"], "ANY")
        self.assertEqual(final_request["contents"][:-2], requests[0]["contents"])
        self.assertEqual(final_request["contents"][-2], {"role": "model", "parts": parts})
        function_response = final_request["contents"][-1]["parts"][0]["functionResponse"]
        self.assertEqual(function_response["id"], "request-123")
        self.assertEqual(function_response["name"], FUNCTION)
        self.assertEqual(function_response["response"], research.search.return_value)
        self.assertEqual(result[1]["sources"], research.search.return_value["sources"])

    async def test_tool_preface_never_reaches_voice_before_search_finishes(self):
        research = backend()
        started, release = asyncio.Event(), asyncio.Event()
        async def search(query):
            started.set()
            await release.wait()
            return {"text": "Informação verificada.", "sources": []}
        research.search.side_effect = search
        response = event([{"text": "Já sei a resposta."}], None) + event([tool_call()])
        async with connection([response, event([{"text": "Resposta verificada."}])], research) as (api, requests, _):
            stream = api.stream("Pesquise isso.")
            first = await anext(stream)
            self.assertEqual(first["phase"], "searching")
            task = asyncio.create_task(anext(stream))
            await asyncio.wait_for(started.wait(), 1)
            self.assertFalse(task.done())
            self.assertEqual(len(requests), 1)
            release.set()
            self.assertEqual((await task)["phase"], "done")
            self.assertEqual([item async for item in stream], ["Resposta verificada."])

    async def test_invalid_queries_multiple_calls_or_unfinished_calls_never_execute(self):
        variants = [
            ([tool_call("")], "STOP"),
            ([tool_call(" " * 5)], "STOP"),
            ([tool_call("a" * 1201)], "STOP"),
            ([tool_call(42)], "STOP"),
            ([{"functionCall": {"name": FUNCTION, "args": {"consulta": "tempo", "shell": "ls"}}}], "STOP"),
            ([{"functionCall": {"name": "executar_terminal", "args": {"consulta": "tempo"}}}], "STOP"),
            ([{"functionCall": {"name": FUNCTION, "args": None}}], "STOP"),
            ([{"functionCall": "invalid"}], "STOP"),
            ([tool_call(), tool_call("segunda consulta")], "STOP"),
            ([tool_call()], "MAX_TOKENS"),
            ([tool_call()], None),
        ]
        for parts, finish in variants:
            with self.subTest(parts=parts, finish=finish):
                research = backend()
                async with connection([event(parts, finish)] * (2 if len(parts) > 1 else 1), research) as (api, requests, _):
                    with self.assertRaises(AnswerError):
                        _ = [item async for item in api.stream("Pesquise.")]
                research.search.assert_not_awaited()
                self.assertEqual(len(requests), 2 if len(parts) > 1 else 1)

    async def test_search_failure_is_reported_safely_without_unverified_model_fallback(self):
        for error, expected in [
            (ResearchError("OpenCode indisponível."), "OpenCode indisponível."),
            (RuntimeError("private-token=do-not-expose"), "Não foi possível concluir a pesquisa na internet. Tente novamente."),
        ]:
            with self.subTest(error=type(error).__name__):
                research = backend()
                research.search.side_effect = error
                async with connection([event([tool_call()]), event([{"text": "Não consegui consultar agora."}])], research) as (api, requests, _):
                    result = [item async for item in api.stream("Pesquise.")]
                self.assertEqual(result[1]["phase"], "error")
                self.assertEqual(result[1]["message"], expected)
                self.assertEqual(result[1]["sources"], [])
                self.assertEqual(result[-1], "Não consegui concluir a pesquisa na internet agora. Tente novamente mais tarde.")
                self.assertEqual(len(requests), 1)
                self.assertNotIn("private-token", json.dumps(result) + json.dumps(requests))

    async def test_second_model_request_cannot_start_another_search(self):
        research = backend()
        async with connection([event([tool_call()]), event([tool_call("pesquisa adicional")])], research) as (api, requests, _):
            with self.assertRaisesRegex(AnswerError, "outra ferramenta"):
                _ = [item async for item in api.stream("Pesquise.")]
        research.search.assert_awaited_once()
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[1]["toolConfig"]["functionCallingConfig"]["mode"], "ANY")

    async def test_cancelling_search_cancels_backend_and_emits_no_late_results(self):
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
        async with connection([event([tool_call()])], research) as (api, requests, streams):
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

    async def test_cancelling_route_before_end_closes_stream_without_executing_tool(self):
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

    async def test_final_response_remains_incremental_and_requires_nonempty_text(self):
        research = backend()
        final = BytesStream([event([{"text": "Primeira parte. "}], None)], asyncio.Event())
        async with connection([event([tool_call()]), final], research) as (api, _, _):
            stream = api.stream("Pesquise.")
            self.assertEqual((await anext(stream))["phase"], "searching")
            self.assertEqual((await anext(stream))["phase"], "done")
            self.assertEqual(await anext(stream), "Primeira parte. ")
            await stream.aclose()
            self.assertTrue(final.closed)
        async with connection([event([tool_call()]), event([{"text": "interno", "thought": True}])], research) as (api, _, _):
            with self.assertRaisesRegex(AnswerError, "após a ferramenta"):
                _ = [item async for item in api.stream("Pesquise.")]

    async def test_research_lifetime_is_closed_only_when_owned(self):
        for owns_research in [False, True]:
            with self.subTest(owns_research=owns_research):
                research = backend()
                async with connection([], research) as (api, _, _):
                    api._owns_research = owns_research
                    await api.aclose()
                self.assertEqual(research.aclose.await_count, int(owns_research))


if __name__ == "__main__":
    unittest.main()
