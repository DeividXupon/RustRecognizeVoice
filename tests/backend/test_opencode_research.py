import asyncio
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import httpx

from xupon.adapters.research.opencode.client import (AGENT, MODEL, OpenCodeResearch, ResearchError,
                               child_environment, load_console_auth, load_settings, permissions,
                               public_url, research_result, server_config, write_console_auth)


def result_message(text="A documentação está em [Ratatui](https://ratatui.rs/)."):
    return {"info": {"modelID": MODEL.split("/")[1], "providerID": "opencode"},
            "parts": [{"type": "text", "text": text}]}


def tool_messages(tool="websearch", status="completed"):
    return [{"parts": [{"type": "tool", "tool": tool, "state": {
        "status": status, "output": "URL: https://ratatui.rs/", "input": {"query": "Ratatui"},
    }}]}]


class ResearchConfigTests(unittest.TestCase):
    def test_only_web_tools_and_exact_model_are_enabled(self):
        config = server_config(load_settings())
        self.assertEqual(config["model"], MODEL)
        self.assertEqual(config["small_model"], MODEL)
        self.assertEqual(config["permission"]["*"], "deny")
        self.assertEqual(config["permission"]["websearch"], "allow")
        # Installed 1.17 /doc PermissionConfig.webfetch is an action enum.
        # Pattern restrictions are accepted by the session PermissionRuleset.
        self.assertEqual(config["permission"]["webfetch"], "allow")
        rules = permissions()
        self.assertIn({"permission": "webfetch", "pattern": "https://*", "action": "allow"}, rules)
        self.assertIn({"permission": "webfetch", "pattern": "*://127.*", "action": "deny"}, rules)
        self.assertEqual(config["agent"][AGENT]["permission"], config["permission"])
        self.assertEqual(config["agent"][AGENT]["steps"], 6)
        self.assertEqual(permissions()[0]["action"], "deny")
        self.assertEqual(config["mcp"], {})
        self.assertEqual(config["plugin"], [])

    def test_service_environment_does_not_inherit_secrets_or_user_config(self):
        with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "secret", "GOOGLE_APPLICATION_CREDENTIALS": "private",
                                     "OPENCODE_CONFIG": "private.json", "EXA_API_KEY": "private",
                                     "OPENCODE_API_KEY": "console-secret"}):
            env = child_environment(Path("/tmp/owned"), "ephemeral", {})
        for key in ("ELEVENLABS_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS", "OPENCODE_CONFIG", "EXA_API_KEY", "OPENCODE_API_KEY"):
            self.assertNotIn(key, env)
        self.assertEqual(env["XDG_CONFIG_HOME"], "/tmp/owned/config")
        self.assertEqual(env["XDG_DATA_HOME"], "/tmp/owned/data")
        self.assertEqual(env["OPENCODE_WEBSEARCH_PROVIDER"], "exa")
        self.assertEqual(env["OPENCODE_DISABLE_EXTERNAL_SKILLS"], "true")
        self.assertEqual(env["OPENCODE_TEST_HOME"], "/tmp/owned")

    def test_rejects_unrequested_model_or_unbounded_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            for config in ({"model": "opencode/paid-model"}, {"max_steps": 100},
                           {"timeout_seconds": 0}, {"enabled": "yes"},
                           {"credentials_file": " "}, {"credentials_file": 123}, []):
                path.write_text(json.dumps(config))
                with self.subTest(config=config), self.assertRaises(ResearchError):
                    load_settings(path)

    def test_result_requires_real_completed_web_tool_and_matching_model(self):
        self.assertEqual(research_result(result_message(), tool_messages())["sources"][0]["url"], "https://ratatui.rs/")
        for messages in ([], tool_messages(status="error"), tool_messages(tool="bash")):
            with self.subTest(messages=messages), self.assertRaises(ResearchError):
                research_result(result_message(), messages)
        reply = result_message()
        reply["info"]["modelID"] = "another-model"
        with self.assertRaises(ResearchError):
            research_result(reply, tool_messages())

    def test_rejects_credentials_in_source_links(self):
        self.assertIsNone(public_url("https://user:secret@example.com/"))
        self.assertIsNone(public_url("file:///etc/passwd"))
        self.assertIsNone(public_url("https://example.com/\nsecret"))
        self.assertEqual(public_url("https://example.com/docs)."), "https://example.com/docs")
        for url in ("http://localhost:8000/", "http://192.168.1.1/", "http://127.0.0.1/",
                    "http://169.254.169.254/", "http://[::1]/", "https://router.local/", "http://2130706433/"):
            with self.subTest(url=url):
                self.assertIsNone(public_url(url))

    def test_sources_must_come_from_web_tool_evidence(self):
        result = research_result(result_message("Veja [inventado](https://inventado.example/)"), tool_messages())
        self.assertEqual([s["url"] for s in result["sources"]], ["https://ratatui.rs/"])

    def test_start_is_idempotent_and_shutdown_owns_only_its_process(self):
        api = OpenCodeResearch({**load_settings(), "enabled": True})
        calls = []
        api._launch = lambda: calls.append(1)
        api.start().start()
        api._thread.join(1)
        self.assertEqual(calls, [1])
        process = Mock(pid=12345)
        process.poll.return_value = None
        api._process = process
        with patch("xupon.adapters.research.opencode.client.os.killpg") as kill:
            api.close()
            api.close()
        kill.assert_called_once()
        process.wait.assert_called_once_with(timeout=2)


class ConsoleCredentialsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.source = self.root / "native" / "opencode" / "auth.json"
        self.source.parent.mkdir(parents=True)
        self.environment = patch.dict(os.environ, {"XDG_DATA_HOME": str(self.root / "native")}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def save(self, data):
        self.source.write_text(json.dumps(data))

    def test_native_console_key_only_is_replicated_privately_and_removed_on_close(self):
        self.save({"opencode": {"type": "api", "key": "console-fake-key", "unused": "private"},
                   "openai": {"type": "oauth", "access": "other-provider-secret"}})
        owned = self.root / "owned"
        owned.mkdir(mode=0o700)
        auth = load_console_auth()
        destination = write_console_auth(owned, auth)
        self.assertEqual(json.loads(destination.read_text()),
                         {"opencode": {"type": "api", "key": "console-fake-key"}})
        self.assertNotIn("other-provider-secret", destination.read_text())
        self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(destination.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(destination.parent.parent.stat().st_mode), 0o700)
        api = OpenCodeResearch({**load_settings(), "enabled": True})
        api._root = owned
        api.close()
        self.assertFalse(owned.exists())
        self.assertTrue(self.source.exists())

    def test_explicit_native_auth_path_is_supported(self):
        self.save({"opencode": {"type": "api", "key": "another-fake-key"}})
        with patch.dict(os.environ, {"XDG_DATA_HOME": str(self.root / "empty")}):
            self.assertEqual(load_console_auth(str(self.source))["key"], "another-fake-key")
        config_path = self.root / "research.json"
        config_path.write_text(json.dumps({"credentials_file": str(self.source)}))
        self.assertEqual(load_settings(config_path)["credentials_file"], str(self.source))

    def test_environment_key_has_priority_and_is_not_forwarded_in_child_environment(self):
        self.source.write_text("malformed-secret")
        with patch.dict(os.environ, {"OPENCODE_API_KEY": " env-fake-key "}):
            auth = load_console_auth()
            self.assertEqual(auth, {"type": "api", "key": "env-fake-key"})
            self.assertNotIn("OPENCODE_API_KEY", child_environment(self.root / "owned", "password", {}))
        for value in ("", "with spaces", "with\nnewline"):
            with self.subTest(value=value), patch.dict(os.environ, {"OPENCODE_API_KEY": value}):
                with self.assertRaises(ResearchError):
                    load_console_auth()

    def test_valid_console_oauth_record_preserves_refresh_fields_and_account(self):
        self.save({"opencode": {"type": "oauth", "access": "access-fake", "refresh": "refresh-fake",
                                "expires": 1, "accountId": "account-fake", "irrelevant": "drop"}})
        self.assertEqual(load_console_auth(), {"type": "oauth", "access": "access-fake",
                                               "refresh": "refresh-fake", "expires": 1,
                                               "accountId": "account-fake"})

    def test_missing_console_record_never_uses_other_provider_credentials(self):
        for records in (None, {}, {"openai": {"type": "api", "key": "other-secret"}}):
            if records is not None:
                self.save(records)
            with self.subTest(records=records), self.assertRaises(ResearchError) as error:
                load_console_auth()
            self.assertIn("não foi encontrada", str(error.exception))
            self.assertNotIn("other-secret", str(error.exception))

    def test_malformed_oversized_and_incomplete_auth_is_sanitized(self):
        for records in ([], {"opencode": "private-secret"},
                        {"opencode": {"type": "api", "key": "bad private-secret"}},
                        {"opencode": {"type": "api", "key": "private-secret\0"}},
                        {"opencode": {"type": "oauth", "access": "private-secret"}},
                        {"opencode": {"type": "oauth", "access": "fake", "refresh": "fake", "expires": float("nan")}}):
            self.save(records)
            with self.subTest(records=records), self.assertRaises(ResearchError) as error:
                load_console_auth()
            self.assertNotIn("private-secret", str(error.exception))
        for raw in ("{private-secret", "private-secret" * 30000):
            self.source.write_text(raw)
            with self.assertRaises(ResearchError) as error:
                load_console_auth()
            self.assertNotIn("private-secret", str(error.exception))

    def test_start_loads_latest_console_record_and_failed_launch_removes_copy(self):
        self.save({"opencode": {"type": "api", "key": "old-fake-key"}})
        store = self.root / "sessions"
        api = OpenCodeResearch({**load_settings(), "enabled": True, "session_directory": str(store)})
        self.save({"opencode": {"type": "api", "key": "new-fake-key"}})
        observed = []
        launches = []
        def failed_launch(*args, **kwargs):
            auth_path = Path(kwargs["env"]["XDG_DATA_HOME"]) / "opencode/auth.json"
            observed.append(json.loads(auth_path.read_text()))
            launches.append(kwargs)
            raise OSError("private-secret failure")
        with patch("xupon.adapters.research.opencode.client.shutil.which", return_value="/fake/opencode"), \
                patch("xupon.adapters.research.opencode.client.subprocess.Popen", side_effect=failed_launch):
            api._launch()
        self.assertEqual(observed, [{"opencode": {"type": "api", "key": "new-fake-key"}}])
        self.assertTrue(api._ready.is_set())
        self.assertTrue(api.issue)
        self.assertNotIn("private-secret", api.issue)
        self.assertFalse(api._root.exists())
        launch = launches[0]
        self.assertEqual(Path(launch["env"]["OPENCODE_DB"]), store / "opencode.db")
        self.assertTrue(Path(launch["env"]["OPENCODE_DB"]).is_absolute())
        self.assertEqual(Path(launch["cwd"]), store / "workspace")
        self.assertNotEqual(Path(launch["cwd"]), api._root)
        self.assertEqual(launch["umask"], 0o077)
        self.assertEqual(Path(launch["env"]["OPENCODE_TEST_HOME"]), api._root)
        self.assertEqual(Path(launch["env"]["XDG_DATA_HOME"]), api._root / "data")
        api.close()
        self.assertTrue((store / "workspace").is_dir())
        self.assertEqual(stat.S_IMODE((store / "workspace").stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(store.stat().st_mode), 0o700)
        self.assertIsNone(api._store_lock)

    def test_missing_auth_does_not_launch_an_unauthenticated_paid_model(self):
        api = OpenCodeResearch({**load_settings(), "enabled": True})
        with patch("xupon.adapters.research.opencode.client.shutil.which", return_value="/fake/opencode"), \
                patch("xupon.adapters.research.opencode.client.subprocess.Popen") as launch:
            api._launch()
        launch.assert_not_called()
        self.assertTrue(api._ready.is_set())
        self.assertIn("Console", api.issue)
        self.assertFalse(api._root.exists())


class ResearchRequestTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.api = OpenCodeResearch({**load_settings(), "enabled": True})
        # Estes testes cobrem o contrato de uma tentativa; a cadeia gratuita
        # e o catálogo têm regressões próprias em test_opencode_free_chain.
        self.api.settings["prefer_free"] = False
        self.api._ready.set()
        self.api._url = "http://127.0.0.1:12345"
        self.api._process = Mock()
        self.api._process.poll.return_value = None
        self.api.start = Mock(return_value=self.api)
        self.requests = []
        self.real_client = httpx.AsyncClient

    def clients(self, handler):
        transport = httpx.MockTransport(handler)
        return patch("xupon.adapters.research.opencode.client.httpx.AsyncClient",
                     side_effect=lambda **kw: self.real_client(transport=transport, **kw))

    def respond(self, request):
        self.requests.append(request)
        path = request.url.path
        if path == "/session":
            return httpx.Response(200, json={"id": "ses_test"})
        if path.endswith("/message"):
            return httpx.Response(200, json=result_message() if request.method == "POST" else tool_messages())
        return httpx.Response(200, json=True)

    async def test_search_uses_isolated_session_exact_model_and_always_cleans_up(self):
        with self.clients(self.respond):
            result = await self.api.search("Documentação Ratatui")
        self.assertIn("Ratatui", result["text"])
        create = json.loads(self.requests[0].content)
        self.assertEqual(create["permission"], permissions())
        prompt = json.loads(self.requests[1].content)
        self.assertEqual(prompt["model"], {"providerID": "opencode", "modelID": "glm-5.3-flash"})
        self.assertEqual(prompt["parts"], [{"type": "text", "text": "Pesquise na internet: Documentação Ratatui"}])
        self.assertEqual([(r.method, r.url.path) for r in self.requests[-2:]],
                         [("POST", "/session/ses_test/abort"), ("DELETE", "/session/ses_test")])
        self.assertNotIn(self.api._password, str(self.requests[1].url))

    async def test_cancellation_aborts_and_deletes_session(self):
        entered = asyncio.Event()
        async def handler(request):
            if request.method == "POST" and request.url.path.endswith("/message"):
                self.requests.append(request)
                entered.set()
                await asyncio.Event().wait()
            return self.respond(request)
        with self.clients(handler):
            task = asyncio.create_task(self.api.search("Ratatui"))
            await asyncio.wait_for(entered.wait(), 1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertEqual([r.url.path for r in self.requests[-2:]],
                         ["/session/ses_test/abort", "/session/ses_test"])

    async def test_http_failure_hides_response_body_and_cleans_session(self):
        def handler(request):
            if request.method == "POST" and request.url.path.endswith("/message"):
                return httpx.Response(401, text="secret-credential")
            return self.respond(request)
        with self.clients(handler), self.assertRaises(ResearchError) as error:
            await self.api.search("Ratatui")
        self.assertNotIn("secret", str(error.exception))
        self.assertEqual(self.requests[-1].method, "DELETE")

    async def test_disabled_missing_or_dead_service_does_not_make_requests(self):
        for condition in ("disabled", "issue", "dead"):
            with self.subTest(condition=condition):
                self.api.enabled = condition != "disabled"
                self.api.issue = "OpenCode não instalado" if condition == "issue" else ""
                self.api._process.poll.return_value = 1 if condition == "dead" else None
                with self.clients(self.respond), self.assertRaises(ResearchError):
                    await self.api.search("Ratatui")
        self.assertEqual(self.requests, [])

    async def test_rejects_invalid_session_id_without_using_it_as_path(self):
        requests = []
        def handler(request):
            requests.append(request)
            return httpx.Response(200, json={"id": "../../private"})
        with self.clients(handler), self.assertRaises(ResearchError):
            await self.api.search("Ratatui")
        self.assertEqual([r.url.path for r in requests], ["/session"])

    async def test_console_quota_retry_fails_promptly_and_aborts_remote_task(self):
        async def handler(request):
            if request.method == "POST" and request.url.path.endswith("/message"):
                await asyncio.Event().wait()
            if request.url.path == "/session/status":
                return httpx.Response(200, json={"ses_test": {
                    "type": "retry", "message": "Free usage exceeded, subscribe to Go; secret upstream details"}})
            return self.respond(request)
        with self.clients(handler), self.assertRaises(ResearchError) as error:
            await asyncio.wait_for(self.api.search("Ratatui"), 2)
        self.assertIn("cota", str(error.exception))
        self.assertNotIn("secret", str(error.exception))
        self.assertEqual(self.requests[-1].method, "DELETE")


if __name__ == "__main__":
    unittest.main()
