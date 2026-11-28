"""Keep successful research history scoped to its conversation across attempts."""

import asyncio
import copy
import json
import stat
import httpx
from xupon.adapters.research.opencode.client import ResearchError
from tests.support.opencode_sessions import CONVERSATION, NEXT_CONVERSATION, PAID
from tests.support.research_sessions import (
    PersistentResearchFixture,
)


class PersistentResearchTests(PersistentResearchFixture):
    async def test_cancellation_preserves_prior_research_and_never_advances_models(
        self,
    ) -> None:
        """Given a research session bound to a conversation,
        When a search is cancelled,
        Then prior research survives and the model chain stops.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_sessions.py#L220-L233
        """
        with self.clients():
            await self.search()
            saved = copy.deepcopy(self.sessions[self.created[0]])
            self.api.settings["prefer_free"] = True
            self.behavior["a-free"] = "stall"
            task = asyncio.create_task(self.search("Agora investigue outra coisa"))
            await asyncio.wait_for(self.entered.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual([p["model"] for p in self.prompts], [PAID, "a-free"])
        self.assertEqual(self.sessions[self.created[0]], saved)
        self.assertIn(("POST", f"/session/{self.created[0]}/abort"), self.calls())

    async def test_failed_cleanup_blocks_other_models_until_history_is_safe(
        self,
    ) -> None:
        """Given a research session bound to a conversation,
        When failed attempt history cannot be cleaned,
        Then another model cannot continue with the unsafe history.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_sessions.py#L235-L256
        """

        async def failed_delete(request):
            if request.method == "DELETE" and "/message/" in request.url.path:
                return httpx.Response(503, text="private service failure")
            return await self.respond(request)

        with self.clients():
            await self.search()
        saved = copy.deepcopy(self.sessions[self.created[0]])
        self.api.settings["prefer_free"] = True
        self.behavior["a-free"] = "error"
        with self.clients(failed_delete), self.assertRaises(ResearchError):
            await self.search("Tente atualizar essas fontes")
        self.assertEqual([p["model"] for p in self.prompts], [PAID, "a-free"])
        metadata = json.loads((self.store / "session.json").read_text())
        self.assertEqual(metadata["pending_message"], self.prompts[-1]["message_id"])
        self.api.settings["prefer_free"] = False
        self.behavior.clear()
        with self.clients():
            await self.search("Agora tente novamente")
        self.assertEqual(self.prompts[-1]["history"], saved)
        self.assertEqual(len(self.created), 1)

    async def test_restart_reuses_persisted_mapping_and_private_files(self) -> None:
        """Given a research session bound to a conversation,
        When the worker restarts,
        Then it restores the persisted session mapping from private files.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_sessions.py#L258-L274
        """
        with self.clients():
            await self.search()
            saved = copy.deepcopy(self.sessions[self.created[0]])
            self.stop_api(self.api)
            restarted = self.new_api()
            await self.search("Continue a pesquisa", api=restarted)
        self.assertEqual(len(self.created), 1)
        self.assertEqual(self.prompts[1]["history"], saved)
        metadata = self.store / "session.json"
        self.assertEqual(stat.S_IMODE(self.store.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(metadata.stat().st_mode), 0o600)
        snapshot = json.loads(metadata.read_text())
        self.assertEqual(snapshot["conversation_id"], CONVERSATION)
        self.assertEqual(snapshot["session_id"], self.created[0])
        self.assertFalse(snapshot.get("pending_message"))
        self.assertNotIn("Documentação", metadata.read_text())

    async def test_callback_after_close_cannot_overwrite_new_owner_session(
        self,
    ) -> None:
        """Given a research session bound to a conversation,
        When a closed owner receives a late callback,
        Then the replacement owner's mapping remains intact.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_sessions.py#L276-L292
        """
        with self.clients():
            await self.search()
            self.stop_api(self.api)
            restarted = self.new_api()
            await self.search(conversation_id=NEXT_CONVERSATION, api=restarted)
            metadata = self.store / "session.json"
            snapshot = metadata.read_bytes()
            self.api._session_state["pending_message"] = "msg_late_callback"
            with self.assertRaises(ResearchError):
                self.api._save_session()
            self.assertEqual(metadata.read_bytes(), snapshot)
            await self.search(
                "Continue a conversa nova",
                conversation_id=NEXT_CONVERSATION,
                api=restarted,
            )
        self.assertEqual(len(self.created), 2)
        self.assertEqual(self.prompts[-1]["session"], self.created[-1])
        self.assertEqual(len(self.prompts[-1]["history"]), 2)

    async def test_malformed_mapping_is_refused_without_leaking_or_holding_lock(
        self,
    ) -> None:
        """Given a research session bound to a conversation,
        When the saved mapping is malformed,
        Then the error hides private details and releases the lock.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_sessions.py#L294-L325
        """
        import fcntl

        self.store.mkdir(mode=0o700)
        metadata = self.store / "session.json"
        valid = {
            "version": 1,
            "conversation_id": CONVERSATION,
            "session_id": "ses_owned",
            "pending_message": None,
        }
        malformed = (
            '{"private-user-content":',
            [],
            {},
            {**valid, "version": 2},
            {**valid, "conversation_id": "private-user-content"},
            {**valid, "session_id": "../../private-user-content"},
            {**valid, "pending_message": "../../private-user-content"},
        )
        with self.clients():
            for value in malformed:
                contents = value if isinstance(value, str) else json.dumps(value)
                metadata.write_text(contents)
                with self.subTest(value=value):
                    api = self.new_api()
                    with self.assertRaises(ResearchError) as error:
                        await self.search(api=api)
                    self.assertNotIn("private-user-content", str(error.exception))
                    self.assertEqual(metadata.read_text(), contents)
                    # A second process must be able to repair or reopen this context
                    # immediately after failure, before the first process closes.
                    with (self.store / ".lock").open("a+") as handle:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.requests, [])
            metadata.write_text("null")
            await self.search(api=self.new_api())
        self.assertEqual(len(self.created), 1)

    async def test_new_question_waits_for_cancelled_attempt_cleanup(self) -> None:
        """Given a research session bound to a conversation,
        When a new question arrives during cancellation cleanup,
        Then it waits for the previous attempt to be cleaned.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_sessions.py#L327-L354
        """
        abort_entered, release_abort = asyncio.Event(), asyncio.Event()

        async def delayed_abort(request):
            if request.url.path.endswith("/abort"):
                abort_entered.set()
                await release_abort.wait()
            return await self.respond(request)

        with self.clients(delayed_abort):
            await self.search()
            saved = copy.deepcopy(self.sessions[self.created[0]])
            self.behavior[PAID] = "stall"
            cancelled = asyncio.create_task(self.search("Pesquisa interrompida"))
            await asyncio.wait_for(self.entered.wait(), 1)
            cancelled.cancel()
            await asyncio.wait_for(abort_entered.wait(), 1)
            self.behavior.clear()
            following = asyncio.create_task(self.search("Pergunta seguinte"))
            try:
                await asyncio.sleep(0.03)
                self.assertEqual(len(self.prompts), 2)
            finally:
                release_abort.set()
            with self.assertRaises(asyncio.CancelledError):
                await cancelled
            await asyncio.wait_for(following, 1)
        self.assertEqual(self.prompts[-1]["history"], saved)

    async def test_restart_cleans_interrupted_attempt_before_next_query(self) -> None:
        """Given a research session bound to a conversation,
        When restart finds an interrupted attempt,
        Then it cleans that attempt before the next query.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_sessions.py#L356-L376
        """
        with self.clients():
            await self.search()
            ident = self.created[0]
            saved = copy.deepcopy(self.sessions[ident])
            self.stop_api(self.api)
            metadata = self.store / "session.json"
            snapshot = json.loads(metadata.read_text())
            snapshot["pending_message"] = "msg_interrupted"
            metadata.write_text(json.dumps(snapshot))
            self.sessions[ident].extend(
                [
                    {
                        "info": {
                            "id": "msg_interrupted",
                            "role": "user",
                            "sessionID": ident,
                        },
                        "parts": [],
                    },
                    {
                        "info": {
                            "id": "msg_incomplete",
                            "role": "assistant",
                            "sessionID": ident,
                            "parentID": "msg_interrupted",
                        },
                        "parts": [],
                    },
                ]
            )
            restarted = self.new_api()
            await self.search("Retome a pesquisa", api=restarted)
        self.assertEqual(len(self.created), 1)
        self.assertEqual(self.prompts[1]["history"], saved)
        self.assertIn(
            ("DELETE", f"/session/{ident}/message/msg_interrupted"), self.calls()
        )
        self.assertIn(
            ("DELETE", f"/session/{ident}/message/msg_incomplete"), self.calls()
        )

    async def test_invalid_context_id_is_rejected_before_network_calls(self) -> None:
        """Given a research session bound to a conversation,
        When a caller supplies an invalid context ID,
        Then no network call is made.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_sessions.py#L378-L383
        """
        with self.clients():
            for value in ("../../another-conversation", "not-a-uuid", 123, {}):
                with self.subTest(value=value), self.assertRaises(ResearchError):
                    await self.search(conversation_id=value)
        self.assertEqual(self.requests, [])
