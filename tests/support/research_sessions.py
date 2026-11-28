"""Shared setup for the opencode sessions scenarios."""

import asyncio
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import httpx
from xupon.adapters.research.opencode.client import OpenCodeResearch, load_settings
from tests.support.opencode_sessions import CONVERSATION, catalog


class PersistentResearchFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.store = Path(self.folder.name) / "private"
        self.settings = {
            **load_settings(),
            "enabled": True,
            "prefer_free": False,
            "session_directory": str(self.store),
        }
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
        # Closing the fake process must release the real local state lock.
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
            self.sessions[ident] = [
                message
                for message in self.sessions[ident]
                if message["info"]["id"] != pieces[3]
            ]
            return httpx.Response(200, json=True)
        if request.method == "GET":
            return httpx.Response(200, json=self.sessions[ident])

        body = json.loads(request.content)
        model = body["model"]["modelID"]
        message_id = body.get("messageID", f"msg_ephemeral{len(self.prompts)}")
        self.prompts.append(
            {
                "session": ident,
                "model": model,
                "message_id": message_id,
                "history": copy.deepcopy(self.sessions[ident]),
            }
        )
        self.sessions[ident].append(
            {
                "info": {"id": message_id, "role": "user", "sessionID": ident},
                "parts": body["parts"],
            }
        )
        answer = {
            "info": {
                "id": f"msg_answer{len(self.prompts)}",
                "role": "assistant",
                "sessionID": ident,
                "parentID": message_id,
                "providerID": "opencode",
                "modelID": model,
            },
            "parts": [{"type": "text", "text": "Documentação: https://ratatui.rs/"}],
        }
        behavior = self.behavior.get(model)
        if behavior == "error":
            answer["info"]["error"] = {"message": "private upstream failure"}
        elif behavior != "no-sources":
            answer["parts"].append(
                {
                    "type": "tool",
                    "tool": "websearch",
                    "state": {
                        "status": "completed",
                        "input": {"query": "Ratatui"},
                        "output": "https://ratatui.rs/",
                    },
                }
            )
        self.sessions[ident].append(answer)
        if behavior == "stall":
            self.entered.set()
            await asyncio.Event().wait()
        return httpx.Response(200, json=answer)

    def clients(self, handler=None):
        transport = httpx.MockTransport(handler or self.respond)
        return patch(
            "xupon.adapters.research.opencode.client.httpx.AsyncClient",
            side_effect=lambda **kw: self.real_client(transport=transport, **kw),
        )

    async def search(
        self, text="Documentação do Ratatui", conversation_id=CONVERSATION, api=None
    ):
        return await (api or self.api).search(text, conversation_id=conversation_id)

    def calls(self):
        return [(request.method, request.url.path) for request in self.requests]
