"""O histórico de pesquisa acompanha a conversa, sem herdar tentativas falhas."""

import asyncio
import copy
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import Mock, patch

import httpx

from xupon.adapters.research.opencode.client import MODEL, OpenCodeResearch, ResearchError, load_settings


CONVERSATION = "a" * 32
NEXT_CONVERSATION = "b" * 32
PAID = MODEL.split("/", 1)[1]


def catalog():
    models = {}
    for ident in ("a-free", "b-free", PAID):
        cost = 0 if ident != PAID else .1
        models[ident] = {
            "id": ident, "providerID": "opencode", "status": "active",
            "cost": {"input": cost, "output": cost},
            "capabilities": {"toolcall": True, "input": {"text": True}, "output": {"text": True}},
        }
    return {"providers": [{"id": "opencode", "models": models}]}


class PersistentResearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.store = Path(self.folder.name) / "private"
        self.settings = {**load_settings(), "enabled": True, "prefer_free": False,
                         "session_directory": str(self.store)}
        self.apis = []
        self.api = self.new_api()
        self.requests, self.prompts, self.created = [], [], []
        self.sessions, self.behavior = {}, {}
        self.entered = asyncio.Event()
        self.real_client = httpx.AsyncClient

    def new_api(self):
        api = OpenCodeResearch(dict(self.settings))
        api._ready.set()
        api._url = "http://127.0.0.1:12345"
        api._process = Mock()
        api._process.poll.return_value = None
        api.start = Mock(return_value=api)
        self.apis.append(api)
        return api

    @staticmethod
    def stop_api(api):
        # O processo é falso; close ainda deve liberar a trava/estado local real.
        api._process = None
        api.close()

    async def asyncTearDown(self):
        for api in self.apis:
            self.stop_api(api)

    async def respond(self, request):
        self.requests.append(request)
        path = request.url.path
        if path == "/config/providers":
            return httpx.Response(200, json=catalog())
        if path == "/session/status":
            return httpx.Response(200, json={})
        if path == "/session" and request.method == "POST":
            ident = f"ses_owned{len(self.created)}"
            self.created.append(ident)
            self.sessions[ident] = []
            return httpx.Response(200, json={"id": ident})
        pieces = path.strip("/").split("/")
        if len(pieces) < 2 or pieces[0] != "session":
            raise AssertionError(f"Rota inesperada: {request.method} {path}")
        ident = pieces[1]
        if ident not in self.sessions:
            return httpx.Response(404, json={"name": "NotFoundError"})
        if len(pieces) == 2:
            if request.method == "DELETE":
                del self.sessions[ident]
                return httpx.Response(200, json=True)
            return httpx.Response(200, json={"id": ident})
        if pieces[2] == "abort":
            return httpx.Response(200, json=True)
        if pieces[2] != "message":
            raise AssertionError(f"Rota inesperada: {request.method} {path}")
        if len(pieces) == 4 and request.method == "DELETE":
            self.sessions[ident] = [message for message in self.sessions[ident]
                                    if message["info"]["id"] != pieces[3]]
            return httpx.Response(200, json=True)
        if request.method == "GET":
            return httpx.Response(200, json=self.sessions[ident])

        body = json.loads(request.content)
        model = body["model"]["modelID"]
        message_id = body.get("messageID", f"msg_ephemeral{len(self.prompts)}")
        self.prompts.append({"session": ident, "model": model, "message_id": message_id,
                             "history": copy.deepcopy(self.sessions[ident])})
        self.sessions[ident].append({
            "info": {"id": message_id, "role": "user", "sessionID": ident},
            "parts": body["parts"],
        })
        answer = {
            "info": {"id": f"msg_answer{len(self.prompts)}", "role": "assistant",
                     "sessionID": ident, "parentID": message_id,
                     "providerID": "opencode", "modelID": model},
            "parts": [{"type": "text", "text": "Documentação: https://ratatui.rs/"}],
        }
        behavior = self.behavior.get(model)
        if behavior == "error":
            answer["info"]["error"] = {"message": "private upstream failure"}
        elif behavior != "no-sources":
            answer["parts"].append({
                "type": "tool", "tool": "websearch",
                "state": {"status": "completed", "input": {"query": "Ratatui"},
                          "output": "https://ratatui.rs/"},
            })
        self.sessions[ident].append(answer)
        if behavior == "stall":
            self.entered.set()
            await asyncio.Event().wait()
        return httpx.Response(200, json=answer)

    def clients(self, handler=None):
        transport = httpx.MockTransport(handler or self.respond)
        return patch("xupon.adapters.research.opencode.client.httpx.AsyncClient",
                     side_effect=lambda **kw: self.real_client(transport=transport, **kw))

    async def search(self, text="Documentação do Ratatui", conversation_id=CONVERSATION, api=None):
        return await (api or self.api).search(text, conversation_id=conversation_id)

    def calls(self):
        return [(request.method, request.url.path) for request in self.requests]

    async def test_voice_reset_removes_previous_session_without_model_call(self):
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

    async def test_reset_with_no_research_does_not_create_opencode_session(self):
        with self.clients():
            await self.api.reset_conversation(NEXT_CONVERSATION)
        self.assertEqual(self.requests, [])

    async def test_failed_remote_cleanup_still_detaches_previous_context(self):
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

    async def test_questions_in_same_conversation_keep_session_and_prior_research(self):
        with self.clients():
            first = await self.search()
            second = await self.search("Veja também os exemplos dessa biblioteca")
        self.assertEqual(len(self.created), 1)
        self.assertEqual(self.prompts[0]["session"], self.prompts[1]["session"])
        self.assertNotEqual(self.prompts[0]["message_id"], self.prompts[1]["message_id"])
        self.assertEqual(len(self.prompts[1]["history"]), 2)
        self.assertTrue(first["sources"] and second["sources"])
        self.assertNotIn(("DELETE", f"/session/{self.created[0]}"), self.calls())

    async def test_new_voice_context_replaces_research_session_without_old_history(self):
        with self.clients():
            await self.search()
            await self.search(conversation_id=NEXT_CONVERSATION)
        self.assertEqual(len(self.created), 2)
        self.assertNotEqual(self.prompts[0]["session"], self.prompts[1]["session"])
        self.assertEqual(self.prompts[1]["history"], [])
        self.assertNotIn(self.created[0], self.sessions)

    async def test_free_fallback_shares_session_but_discards_failed_attempts(self):
        with self.clients():
            await self.search()
            saved = copy.deepcopy(self.sessions[self.created[0]])
            self.api.settings["prefer_free"] = True
            self.behavior.update({"a-free": "error", "b-free": "no-sources"})
            result = await self.search("Pesquise mais detalhes")
        self.assertEqual(len(self.created), 1)
        self.assertEqual([p["model"] for p in self.prompts], [PAID, "a-free", "b-free", PAID])
        self.assertEqual(result["model"], MODEL)
        for prompt in self.prompts[1:]:
            self.assertEqual(prompt["history"], saved)
        self.assertEqual(len(self.sessions[self.created[0]]), 4)
        self.assertNotIn("private upstream", repr(result))

    async def test_previous_sources_cannot_validate_a_new_query_without_web_lookup(self):
        with self.clients():
            await self.search()
            saved = copy.deepcopy(self.sessions[self.created[0]])
            self.behavior[PAID] = "no-sources"
            with self.assertRaises(ResearchError):
                await self.search("Confira os detalhes atuais")
        self.assertEqual(self.sessions[self.created[0]], saved)

    async def test_cancellation_preserves_prior_research_and_never_advances_models(self):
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

    async def test_failed_cleanup_blocks_other_models_until_history_is_safe(self):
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

    async def test_restart_reuses_persisted_mapping_and_private_files(self):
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

    async def test_callback_after_close_cannot_overwrite_new_owner_session(self):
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
            await self.search("Continue a conversa nova", conversation_id=NEXT_CONVERSATION,
                              api=restarted)
        self.assertEqual(len(self.created), 2)
        self.assertEqual(self.prompts[-1]["session"], self.created[-1])
        self.assertEqual(len(self.prompts[-1]["history"]), 2)

    async def test_malformed_mapping_is_refused_without_leaking_or_holding_lock(self):
        import fcntl

        self.store.mkdir(mode=0o700)
        metadata = self.store / "session.json"
        valid = {"version": 1, "conversation_id": CONVERSATION,
                 "session_id": "ses_owned", "pending_message": None}
        malformed = (
            '{"private-user-content":', [], {},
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
                    # Comprova a liberação antes de close(): outro processo deve
                    # conseguir corrigir/reabrir o contexto após a falha.
                    with (self.store / ".lock").open("a+") as handle:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.requests, [])
            metadata.write_text("null")
            await self.search(api=self.new_api())
        self.assertEqual(len(self.created), 1)

    async def test_new_question_waits_for_cancelled_attempt_cleanup(self):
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
                await asyncio.sleep(.03)
                self.assertEqual(len(self.prompts), 2)
            finally:
                release_abort.set()
            with self.assertRaises(asyncio.CancelledError):
                await cancelled
            await asyncio.wait_for(following, 1)
        self.assertEqual(self.prompts[-1]["history"], saved)

    async def test_restart_cleans_interrupted_attempt_before_next_query(self):
        with self.clients():
            await self.search()
            ident = self.created[0]
            saved = copy.deepcopy(self.sessions[ident])
            self.stop_api(self.api)
            metadata = self.store / "session.json"
            snapshot = json.loads(metadata.read_text())
            snapshot["pending_message"] = "msg_interrupted"
            metadata.write_text(json.dumps(snapshot))
            self.sessions[ident].extend([
                {"info": {"id": "msg_interrupted", "role": "user", "sessionID": ident}, "parts": []},
                {"info": {"id": "msg_incomplete", "role": "assistant", "sessionID": ident,
                          "parentID": "msg_interrupted"}, "parts": []},
            ])
            restarted = self.new_api()
            await self.search("Retome a pesquisa", api=restarted)
        self.assertEqual(len(self.created), 1)
        self.assertEqual(self.prompts[1]["history"], saved)
        self.assertIn(("DELETE", f"/session/{ident}/message/msg_interrupted"), self.calls())
        self.assertIn(("DELETE", f"/session/{ident}/message/msg_incomplete"), self.calls())

    async def test_invalid_context_id_is_rejected_before_network_calls(self):
        with self.clients():
            for value in ("../../another-conversation", "not-a-uuid", 123, {}):
                with self.subTest(value=value), self.assertRaises(ResearchError):
                    await self.search(conversation_id=value)
        self.assertEqual(self.requests, [])


if __name__ == "__main__":
    unittest.main()
