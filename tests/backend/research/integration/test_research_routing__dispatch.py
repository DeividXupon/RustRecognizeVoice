"""Behavior tests for research routing."""

import asyncio
import json
import unittest
from xupon.conversation.ports import AnswerError
from xupon.conversation.tool_dispatch import FUNCTION
from tests.support.tool_stream import event, tool_call, backend, connection


class ResearchRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_research_gets_conversation_id_without_sending_it_to_gemini(
        self,
    ) -> None:
        """Given a synthetic writer and research provider,
        When research receives a conversation ID,
        Then the research backend sees it and the model payload omits it.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_routing.py#L63-L74
        """
        research = backend()
        conversation_id = "a" * 32
        responses = [
            event([tool_call("Consulta pública")]),
            event([{"text": "Resposta."}]),
        ]
        history = [{"role": "user", "text": "Detalhe privado da conversa."}]
        async with connection(responses, research) as (api, requests, _):
            result = [
                item
                async for item in api.stream(
                    "Pesquise.", history, conversation_id=conversation_id
                )
            ]
        research.search.assert_awaited_once_with(
            "Consulta pública", conversation_id=conversation_id
        )
        self.assertEqual(result[-1], "Resposta.")
        self.assertNotIn(conversation_id, json.dumps(requests))
        self.assertNotIn("Detalhe privado", str(research.search.call_args))

    async def test_model_selection_is_visible_but_not_sent_as_answer_context(
        self,
    ) -> None:
        """Given a synthetic writer and research provider,
        When the research model is selected,
        Then the user can see the selection and it stays outside answer context.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_routing.py#L76-L93
        """
        for free, model, issue in (
            (True, "opencode/big-pickle", ""),
            (False, "opencode/glm-5.3-flash", "Catálogo indisponível"),
        ):
            with self.subTest(free=free):
                research = backend()
                research.search.return_value.update(
                    model=model,
                    free_model=free,
                    catalog_issue=issue,
                    attempts=[
                        {"model": "opencode/first-free", "status": "unavailable"},
                        {"model": model, "status": "success"},
                    ],
                )
                async with connection(
                    [event([tool_call()]), event([{"text": "Resposta."}])], research
                ) as (api, requests, _):
                    result = [item async for item in api.stream("Pesquise.")]
                message = result[1]["message"]
                self.assertIn(model, message)
                self.assertIn("gratuito" if free else "reserva", message)
                self.assertIn("2 tentativas", message)
                self.assertEqual(
                    "catálogo gratuito indisponível" in message, bool(issue)
                )
                response = requests[1]["contents"][-1]["parts"][0]["functionResponse"][
                    "response"
                ]
                self.assertEqual(set(response), {"text", "sources"})

    async def test_direct_answer_uses_one_gemini_request_and_no_research(self) -> None:
        """Given a synthetic writer and research provider,
        When the model chooses a direct answer,
        Then one model request occurs and research is never called.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_routing.py#L95-L107
        """
        research = backend()
        response = event([{"text": "Raciocínio interno", "thought": True}], None)
        response += event([{"text": "[normal] A capital "}], None)
        response += event([{"text": "é Brasília."}])
        async with connection([response], research) as (api, requests, streams):
            result = [item async for item in api.stream("Qual é a capital do Brasil?")]
        self.assertEqual(result, ["[normal] A capital ", "é Brasília."])
        self.assertEqual(len(requests), 1)
        self.assertEqual(
            requests[0]["toolConfig"]["functionCallingConfig"]["mode"], "ANY"
        )
        self.assertEqual(
            requests[0]["tools"][0]["functionDeclarations"][0]["name"], FUNCTION
        )
        research.search.assert_not_awaited()
        self.assertTrue(streams[0].closed)

    async def test_research_receives_only_query_and_gemini_retains_context_and_signatures(
        self,
    ) -> None:
        """Given a synthetic writer and research provider,
        When the model invokes research,
        Then only the query reaches research and writing context and signatures stay with the writer.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_routing.py#L109-L133
        """
        research = backend()
        query = "previsão do tempo em São Paulo amanhã"
        signature = "opaque-thought-signature"
        part = {
            **tool_call("  " + query + "  ", id="request-123"),
            "thoughtSignature": signature,
        }
        parts = [{"text": "Prefácio que não deve ser falado."}, part]
        history = [
            {"role": "user", "text": "Contexto privado que não deve ir ao OpenCode."},
            {"role": "model", "text": "Falamos sobre São Paulo."},
        ]
        async with connection(
            [event(parts), event([{"text": "Leve um guarda-chuva."}])], research
        ) as (api, requests, _):
            result = [item async for item in api.stream("E amanhã?", history)]
        self.assertEqual(
            [item["phase"] for item in result if isinstance(item, dict)],
            ["searching", "done"],
        )
        self.assertEqual(
            [item for item in result if isinstance(item, str)],
            ["Leve um guarda-chuva."],
        )
        research.search.assert_awaited_once_with(query)
        self.assertEqual(len(requests), 2)
        final_request = requests[1]
        self.assertEqual(
            final_request["toolConfig"]["functionCallingConfig"]["mode"], "ANY"
        )
        self.assertEqual(final_request["contents"][:-2], requests[0]["contents"])
        self.assertEqual(
            final_request["contents"][-2], {"role": "model", "parts": parts}
        )
        function_response = final_request["contents"][-1]["parts"][0][
            "functionResponse"
        ]
        self.assertEqual(function_response["id"], "request-123")
        self.assertEqual(function_response["name"], FUNCTION)
        self.assertEqual(function_response["response"], research.search.return_value)
        self.assertEqual(result[1]["sources"], research.search.return_value["sources"])

    async def test_tool_preface_never_reaches_voice_before_search_finishes(
        self,
    ) -> None:
        """Given a synthetic writer and research provider,
        When the model streams a tool preface,
        Then the preface cannot reach speech before the lookup completes.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_routing.py#L135-L154
        """
        research = backend()
        started, release = asyncio.Event(), asyncio.Event()

        async def search(query):
            started.set()
            await release.wait()
            return {"text": "Informação verificada.", "sources": []}

        research.search.side_effect = search
        response = event([{"text": "Já sei a resposta."}], None) + event([tool_call()])
        async with connection(
            [response, event([{"text": "Resposta verificada."}])], research
        ) as (api, requests, _):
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

    async def test_invalid_queries_multiple_calls_or_unfinished_calls_never_execute(
        self,
    ) -> None:
        """Given a synthetic writer and research provider,
        When queries are invalid or calls are multiple or unfinished,
        Then no research tool executes.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_routing.py#L156-L177
        """
        variants = [
            ([tool_call("")], "STOP"),
            ([tool_call(" " * 5)], "STOP"),
            ([tool_call("a" * 1201)], "STOP"),
            ([tool_call(42)], "STOP"),
            (
                [
                    {
                        "functionCall": {
                            "name": FUNCTION,
                            "args": {"consulta": "tempo", "shell": "ls"},
                        }
                    }
                ],
                "STOP",
            ),
            (
                [
                    {
                        "functionCall": {
                            "name": "executar_terminal",
                            "args": {"consulta": "tempo"},
                        }
                    }
                ],
                "STOP",
            ),
            ([{"functionCall": {"name": FUNCTION, "args": None}}], "STOP"),
            ([{"functionCall": "invalid"}], "STOP"),
            ([tool_call(), tool_call("segunda consulta")], "STOP"),
            ([tool_call()], "MAX_TOKENS"),
            ([tool_call()], None),
        ]
        for parts, finish in variants:
            with self.subTest(parts=parts, finish=finish):
                research = backend()
                async with connection(
                    [event(parts, finish)] * (2 if len(parts) > 1 else 1), research
                ) as (api, requests, _):
                    with self.assertRaises(AnswerError):
                        _ = [item async for item in api.stream("Pesquise.")]
                research.search.assert_not_awaited()
                self.assertEqual(len(requests), 2 if len(parts) > 1 else 1)
