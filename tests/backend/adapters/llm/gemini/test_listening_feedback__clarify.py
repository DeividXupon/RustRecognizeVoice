"""Behavior tests for listening feedback."""

import json
import unittest
from unittest.mock import AsyncMock, Mock
import httpx
from xupon.adapters.llm.gemini.streaming import GoogleStreamingAnswers
from tests.support.streams import BytesStream, event
from xupon.conversation.ports import AnswerError
from xupon.conversation.tool_dispatch import RESPONSE_FUNCTION


from tests.support.listening import response_event


class ClarificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_clarification_preserves_history_but_cannot_call_research_or_games(
        self,
    ) -> None:
        """Given a clarification turn,
        When the model has chat history,
        Then it can clarify using history but cannot call research or game tools.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_listening_feedback.py#L269-L285
        """
        requests = []

        async def handler(request):
            requests.append(json.loads(request.content))
            return httpx.Response(
                200, stream=BytesStream([response_event("Uma dúvida sobre o quê?")])
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            api = GoogleStreamingAnswers(
                "xupon-test-project",
                auth=Mock(token=AsyncMock(return_value="private")),
                client=client,
            )
            api.research, api.play_tv = Mock(), Mock()
            history = [dict(role="user", text="Vamos conversar sobre viagens.")]
            result = [
                text
                async for text in api.stream("uma dúvida em", history, clarify=True)
            ]
            api.research.search.assert_not_called()
            api.play_tv.execute.assert_not_called()
        self.assertEqual(result, ["Uma dúvida sobre o quê?"])
        self.assertEqual(
            requests[0]["contents"][0]["parts"][0]["text"], history[0]["text"]
        )
        self.assertEqual(
            [f["name"] for f in requests[0]["tools"][0]["functionDeclarations"]],
            [RESPONSE_FUNCTION],
        )
        self.assertEqual(requests[0]["generationConfig"]["maxOutputTokens"], 96)

    async def test_semantic_clarification_handles_unrecognized_fragment_in_one_request(
        self,
    ) -> None:
        """Given a clarification turn,
        When the user supplies an unrecognized fragment,
        Then one provider request returns the clarification.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_listening_feedback.py#L287-L304
        """
        requests, intents = [], []

        async def handler(request):
            requests.append(json.loads(request.content))
            return httpx.Response(
                200,
                stream=BytesStream(
                    [
                        event("Um prefácio que não deve ser falado."),
                        response_event("O que exatamente você quer fazer?"),
                    ]
                ),
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            api = GoogleStreamingAnswers(
                "xupon-test-project",
                auth=Mock(token=AsyncMock(return_value="private")),
                client=client,
                research=Mock(),
                play_tv=Mock(),
            )
            result = [
                text
                async for text in api.stream(
                    "Não, o que eu quero, bem, é fazeeer...", on_intent=intents.append
                )
            ]
            api.research.search.assert_not_called()
            api.play_tv.execute.assert_not_called()
        self.assertEqual(result, ["O que exatamente você quer fazer?"])
        self.assertEqual(intents, ["clarify"])
        self.assertEqual(len(requests), 1)
        self.assertEqual(
            requests[0]["toolConfig"]["functionCallingConfig"]["mode"], "ANY"
        )

    async def test_long_or_theatrical_clarification_is_not_sent_to_voice(self) -> None:
        """Given a clarification turn,
        When a clarification is excessively long or theatrical,
        Then the unsuitable prompt is withheld from speech.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_listening_feedback.py#L306-L318
        """
        for text in (
            "Uma introdução " * 20 + "Qual informação falta?",
            "[laughs] O que falta?",
            "O que falta? Como assim?",
            "Respire fundo e organize as ideias.",
        ):
            with self.subTest(text=text):
                intents = []

                async def handler(request):
                    return httpx.Response(
                        200, stream=BytesStream([response_event(text)])
                    )

                async with httpx.AsyncClient(
                    transport=httpx.MockTransport(handler)
                ) as client:
                    api = GoogleStreamingAnswers(
                        "xupon-test-project",
                        auth=Mock(token=AsyncMock(return_value="private")),
                        client=client,
                    )
                    with self.assertRaises(AnswerError):
                        _ = [
                            part
                            async for part in api.stream(
                                "algo incompleto", on_intent=intents.append
                            )
                        ]
                self.assertEqual(intents, [])
