"""Behavior tests for opencode play tv."""

import asyncio
import json
import os
import subprocess
from pathlib import Path
import shlex
import tempfile
import unittest
from unittest.mock import Mock, patch
import httpx
from xupon.adapters.media_control.opencode.client import AGENT, OpenCodePlayTV
from xupon.features.media_control.service import PlayTVError, load_config, save_json


class PlayServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.skill = self.root / "SKILL.md"
        self.skill.write_text(
            "---\nname: play-tv\ndescription: Jogar na TV\n---\nPreserve os saves."
        )
        self.api = OpenCodePlayTV(
            {
                **load_config(),
                "enabled": True,
                "state_directory": str(self.root / "state"),
                "skill_file": str(self.skill),
            }
        )
        self.api._ready.set()
        self.api._url = "http://127.0.0.1:12345"
        self.api._process = Mock()
        self.api._process.poll.return_value = None
        self.api.start = Mock(return_value=self.api)
        self.calls = []
        self.entered = asyncio.Event()
        self.behavior = "success"
        self.real_client = httpx.AsyncClient

    async def asyncTearDown(self):
        self.api._process = None
        self.api.close()
        self.folder.cleanup()

    async def handler(self, request):
        self.calls.append(request)
        if request.url.path == "/session":
            return httpx.Response(200, json={"id": "ses_playtest"})
        if request.url.path.endswith("/message"):
            body = json.loads(request.content)
            self.assertEqual(body["agent"], AGENT)
            command = body["parts"][0]["text"].split("\n", 1)[1]
            self.job_path = Path(shlex.split(command)[-1])
            self.entered.set()
            if self.behavior == "stall":
                await asyncio.Event().wait()
            if self.behavior == "run_bridge":
                self.bridge_command = command
                completed = subprocess.run(
                    shlex.split(command),
                    cwd=self.root,
                    env={"PATH": ""},
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=10,
                )
                self.bridge_result = json.loads(completed.stdout)
            elif self.behavior != "hallucination":
                job = json.loads(self.job_path.read_text())
                job.update(
                    state="done",
                    result={
                        "status": "blocked",
                        "game": "majora",
                        "message": "Outro jogo está aberto.",
                    },
                )
                save_json(self.job_path, job)
            if self.behavior == "failed_after_action":
                return httpx.Response(500, json={"private": "upstream-secret"})
            return httpx.Response(
                200, json={"parts": [{"type": "text", "text": "Abri todos os jogos!"}]}
            )
        return httpx.Response(200, json=True)

    def clients(self):
        return patch(
            "xupon.adapters.media_control.opencode.client.httpx.AsyncClient",
            side_effect=lambda **kw: self.real_client(
                transport=httpx.MockTransport(self.handler), **kw
            ),
        )

    async def test_only_exact_bridge_command_and_named_skill_are_permitted(
        self,
    ) -> None:
        """Given a synthetic media-control service,
        When the model requests a bridge command or skill,
        Then only the configured command and named skill are permitted.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_play_tv.py#L68-L80
        """
        with self.clients():
            result = await self.api.execute("majora", destination="tv")
        self.assertEqual(result["status"], "blocked")
        self.assertNotIn("todos", str(result))
        create = json.loads(self.calls[0].content)
        rules = create["permission"]
        self.assertEqual(
            rules[0], {"permission": "*", "pattern": "*", "action": "deny"}
        )
        self.assertEqual(
            rules[1], {"permission": "skill", "pattern": "play-tv", "action": "allow"}
        )
        self.assertEqual(rules[2]["permission"], "bash")
        self.assertNotIn("*", rules[2]["pattern"])
        self.assertNotIn("web", str(rules))
        self.assertEqual([r.method for r in self.calls[-2:]], ["POST", "DELETE"])

    async def test_exact_packaged_bridge_runs_from_an_isolated_directory(self) -> None:
        """Given a synthetic media-control service,
        When the packaged bridge is invoked outside the checkout,
        Then it runs from the isolated service directory.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_play_tv.py#L82-L92
        """
        self.behavior = "run_bridge"
        self.api.config["skill_file"] = os.path.relpath(self.skill)
        with self.clients():
            result = await self.api.execute("majora", check_only=True)
        permission = json.loads(self.calls[0].content)["permission"][-1]
        self.assertEqual(permission["pattern"], self.bridge_command)
        self.assertEqual(self.bridge_result, result)
        self.assertEqual(result["status"], "error")
        self.assertIn("PowerShell", result["message"])
        self.assertEqual(json.loads(self.job_path.read_text())["state"], "done")

    async def test_model_cannot_claim_execution_without_bridge_evidence(self) -> None:
        """Given a synthetic media-control service,
        When the model reports success without bridge evidence,
        Then the action is not reported as executed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_play_tv.py#L94-L99
        """
        self.behavior = "hallucination"
        with self.clients():
            result = await self.api.execute("majora", destination="tv")
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(json.loads(self.job_path.read_text())["state"], "cancelled")

    async def test_network_failure_after_action_uses_evidence_without_retry(
        self,
    ) -> None:
        """Given a synthetic media-control service,
        When the network fails after execution,
        Then the recorded evidence is used without repeating the action.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_play_tv.py#L101-L107
        """
        self.behavior = "failed_after_action"
        with self.clients():
            result = await self.api.execute("majora", destination="tv")
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(sum(r.url.path.endswith("/message") for r in self.calls), 1)
        self.assertNotIn("secret", str(result))

    async def test_cancel_aborts_session_and_invalidates_unstarted_job(self) -> None:
        """Given a synthetic media-control service,
        When a pending launch is cancelled,
        Then the session aborts and the queued job is invalidated.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_play_tv.py#L109-L118
        """
        self.behavior = "stall"
        with self.clients():
            task = asyncio.create_task(self.api.execute("majora", destination="tv"))
            await asyncio.wait_for(self.entered.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual(json.loads(self.job_path.read_text())["state"], "cancelled")
        self.assertEqual(
            [r.url.path for r in self.calls[-2:]],
            ["/session/ses_playtest/abort", "/session/ses_playtest"],
        )

    async def test_check_only_is_carried_to_trusted_job_not_selected_by_llm(
        self,
    ) -> None:
        """Given a synthetic media-control service,
        When a check-only request reaches the helper,
        Then the job retains the caller's check-only choice.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_play_tv.py#L120-L123
        """
        with self.clients():
            await self.api.execute("majora", check_only=True)
        self.assertEqual(json.loads(self.job_path.read_text())["mode"], "check")

    def test_copies_only_requested_skill_into_isolated_service(self) -> None:
        """Given a synthetic media-control service,
        When the service prepares its skill directory,
        Then only the requested skill is copied.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_play_tv.py#L125-L134
        """
        root = self.root / "runtime"
        config = self.api._server_config(root)
        self.assertEqual(config["default_agent"], AGENT)
        self.assertEqual(config["permission"]["*"], "deny")
        self.assertNotIn("websearch", config["permission"])
        self.assertNotIn("xupon-research", config["agent"])
        copied = root / "skills/play-tv/SKILL.md"
        self.assertEqual(copied.read_text(), self.skill.read_text())
        self.assertEqual(copied.stat().st_mode & 0o777, 0o600)

    async def test_changing_skill_restarts_only_owned_service_and_replaces_snapshot(
        self,
    ) -> None:
        """Given a synthetic media-control service,
        When the configured skill changes,
        Then only the owned service restarts with the replacement snapshot.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_play_tv.py#L136-L152
        """
        await self.api._refresh()
        old = self.root / "old"
        self.api._server_config(old)
        self.api._root = old
        self.api._thread = Mock()
        self.api._thread.is_alive.return_value = False
        stop = self.api._stop_process = Mock()
        self.skill.write_text("---\nname: play-tv\n---\nNunca use a instalação antiga.")
        await self.api._refresh()
        stop.assert_called_once()
        self.assertFalse(old.exists())
        self.assertIsNone(self.api._thread)
        self.assertFalse(self.api._ready.is_set())
        new = self.root / "new"
        self.api._server_config(new)
        self.assertIn("Nunca use", (new / "skills/play-tv/SKILL.md").read_text())

    async def test_same_skill_keeps_service_and_config_file_is_reloaded(self) -> None:
        """Given a synthetic media-control service,
        When the service receives another request for the same skill,
        Then the service is reused and its configuration is reloaded.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_play_tv.py#L154-L169
        """
        config_path = self.root / "play-tv.json"
        save_json(config_path, self.api.config)
        self.api.config_file = str(config_path)
        await self.api._refresh()
        thread = self.api._thread = Mock()
        thread.is_alive.return_value = False
        stop = self.api._stop_process = Mock()
        await self.api._refresh()
        stop.assert_not_called()
        config = json.loads(config_path.read_text())
        config["games"]["majora"]["label"] = "Instalação atual"
        save_json(config_path, config)
        await self.api._refresh()
        self.assertEqual(
            self.api.config["games"]["majora"]["label"], "Instalação atual"
        )
        stop.assert_called_once()

    async def test_disabled_then_reenabled_config_is_read_on_next_request(self) -> None:
        """Given a synthetic media-control service,
        When a disabled service is re-enabled,
        Then the next request reads the new configuration.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_play_tv.py#L171-L179
        """
        self.api.config["enabled"] = False
        with self.clients(), self.assertRaises(PlayTVError):
            await self.api.execute("majora", destination="pc")
        self.assertEqual(self.calls, [])
        self.api.config["enabled"] = True
        with self.clients():
            result = await self.api.execute("majora", destination="pc")
        self.assertEqual(result["status"], "blocked")
