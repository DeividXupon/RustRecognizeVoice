"""Keep successful research history scoped to its conversation across attempts."""

import copy
import json
import httpx
from xupon.adapters.research.opencode.client import MODEL, ResearchError
from tests.support.opencode_sessions import NEXT_CONVERSATION, PAID
from tests.support.research_sessions import (
    PersistentResearchFixture,
)


class PersistentResearchTests(PersistentResearchFixture):
    async def test_voice_reset_removes_previous_session_without_model_call(
        self,
    ) -> None:
        """Given a research session bound to a conversation,
        When the user resets the voice conversation,
        Then the old session is removed without calling the model.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_sessions.py#L143-L153
        """
        with self.clients():
            await self.search()
            count = len(self.prompts)
            await self.api.reset_conversation(NEXT_CONVERSATION)
            self.assertEqual(len(self.prompts), count)
            self.assertNotIn(self.created[0], self.sessions)
            self.assertIsNone(json.loads((self.store / "session.json").read_text()))
            await self.search(conversation_id=NEXT_CONVERSATION)
        self.assertEqual(len(self.created), 2)
        self.assertEqual(self.prompts[-1]["history"], [])

    async def test_reset_with_no_research_does_not_create_opencode_session(
        self,
    ) -> None:
        """Given a research session bound to a conversation,
        When a reset occurs before any search,
        Then no remote session is created.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_sessions.py#L155-L158
        """
        with self.clients():
            await self.api.reset_conversation(NEXT_CONVERSATION)
        self.assertEqual(self.requests, [])

    async def test_failed_remote_cleanup_still_detaches_previous_context(self) -> None:
        """Given a research session bound to a conversation,
        When remote cleanup fails on reset,
        Then the previous context is still detached.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_sessions.py#L160-L174
        """
        with self.clients():
            await self.search()

        async def handler(request):
            if request.method == "DELETE":
                return httpx.Response(503, json={"message": "private upstream"})
            return await self.respond(request)

        with self.clients(handler), self.assertRaises(ResearchError) as error:
            await self.api.reset_conversation(NEXT_CONVERSATION)
        self.assertNotIn("private", str(error.exception))
        self.assertIsNone(self.api._session_state)
        self.assertIsNone(json.loads((self.store / "session.json").read_text()))
        with self.clients():
            await self.search(conversation_id=NEXT_CONVERSATION)
        self.assertEqual(self.prompts[-1]["history"], [])

    async def test_questions_in_same_conversation_keep_session_and_prior_research(
        self,
    ) -> None:
        """Given a research session bound to a conversation,
        When the user asks another question in the same conversation,
        Then the session and prior research are retained.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_sessions.py#L176-L185
        """
        with self.clients():
            first = await self.search()
            second = await self.search("Veja também os exemplos dessa biblioteca")
        self.assertEqual(len(self.created), 1)
        self.assertEqual(self.prompts[0]["session"], self.prompts[1]["session"])
        self.assertNotEqual(
            self.prompts[0]["message_id"], self.prompts[1]["message_id"]
        )
        self.assertEqual(len(self.prompts[1]["history"]), 2)
        self.assertTrue(first["sources"] and second["sources"])
        self.assertNotIn(("DELETE", f"/session/{self.created[0]}"), self.calls())

    async def test_new_voice_context_replaces_research_session_without_old_history(
        self,
    ) -> None:
        """Given a research session bound to a conversation,
        When a new voice context starts,
        Then the old research history is excluded from its session.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_sessions.py#L187-L194
        """
        with self.clients():
            await self.search()
            await self.search(conversation_id=NEXT_CONVERSATION)
        self.assertEqual(len(self.created), 2)
        self.assertNotEqual(self.prompts[0]["session"], self.prompts[1]["session"])
        self.assertEqual(self.prompts[1]["history"], [])
        self.assertNotIn(self.created[0], self.sessions)

    async def test_free_fallback_shares_session_but_discards_failed_attempts(
        self,
    ) -> None:
        """Given a research session bound to a conversation,
        When one eligible model fails before a fallback succeeds,
        Then the session is reused after failed attempt messages are removed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_sessions.py#L196-L209
        """
        with self.clients():
            await self.search()
            saved = copy.deepcopy(self.sessions[self.created[0]])
            self.api.settings["prefer_free"] = True
            self.behavior.update({"a-free": "error", "b-free": "no-sources"})
            result = await self.search("Pesquise mais detalhes")
        self.assertEqual(len(self.created), 1)
        self.assertEqual(
            [p["model"] for p in self.prompts], [PAID, "a-free", "b-free", PAID]
        )
        self.assertEqual(result["model"], MODEL)
        for prompt in self.prompts[1:]:
            self.assertEqual(prompt["history"], saved)
        self.assertEqual(len(self.sessions[self.created[0]]), 4)
        self.assertNotIn("private upstream", repr(result))

    async def test_previous_sources_cannot_validate_a_new_query_without_web_lookup(
        self,
    ) -> None:
        """Given a research session bound to a conversation,
        When a new question has no fresh web lookup,
        Then older sources cannot validate its answer.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_sessions.py#L211-L218
        """
        with self.clients():
            await self.search()
            saved = copy.deepcopy(self.sessions[self.created[0]])
            self.behavior[PAID] = "no-sources"
            with self.assertRaises(ResearchError):
                await self.search("Confira os detalhes atuais")
        self.assertEqual(self.sessions[self.created[0]], saved)
