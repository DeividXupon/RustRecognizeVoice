"""Behavior tests for opencode research."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from xupon.adapters.research.opencode.client import (
    AGENT,
    MODEL,
    OpenCodeResearch,
    ResearchError,
    child_environment,
    load_settings,
    permissions,
    public_url,
    research_result,
    server_config,
)


from tests.support.research_service import result_message, tool_messages


class ResearchConfigTests(unittest.TestCase):
    def test_only_web_tools_and_exact_model_are_enabled(self) -> None:
        """Given a configured local research service,
        When its model permissions are built,
        Then only web tools and the exact selected model are enabled.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L30-L46
        """
        config = server_config(load_settings())
        self.assertEqual(config["model"], MODEL)
        self.assertEqual(config["small_model"], MODEL)
        self.assertEqual(config["permission"]["*"], "deny")
        self.assertEqual(config["permission"]["websearch"], "allow")
        # Installed 1.17 /doc PermissionConfig.webfetch is an action enum.
        # Pattern restrictions are accepted by the session PermissionRuleset.
        self.assertEqual(config["permission"]["webfetch"], "allow")
        rules = permissions()
        self.assertIn(
            {"permission": "webfetch", "pattern": "https://*", "action": "allow"}, rules
        )
        self.assertIn(
            {"permission": "webfetch", "pattern": "*://127.*", "action": "deny"}, rules
        )
        self.assertEqual(config["agent"][AGENT]["permission"], config["permission"])
        self.assertEqual(config["agent"][AGENT]["steps"], 6)
        self.assertEqual(permissions()[0]["action"], "deny")
        self.assertEqual(config["mcp"], {})
        self.assertEqual(config["plugin"], [])

    def test_service_environment_does_not_inherit_secrets_or_user_config(self) -> None:
        """Given a configured local research service,
        When the service is launched,
        Then its environment excludes user configuration and unrelated secrets.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L48-L59
        """
        with patch.dict(
            os.environ,
            {
                "ELEVENLABS_API_KEY": "secret",
                "GOOGLE_APPLICATION_CREDENTIALS": "private",
                "OPENCODE_CONFIG": "private.json",
                "EXA_API_KEY": "private",
                "OPENCODE_API_KEY": "console-secret",
            },
        ):
            env = child_environment(Path("/tmp/owned"), "ephemeral", {})
        for key in (
            "ELEVENLABS_API_KEY",
            "GOOGLE_APPLICATION_CREDENTIALS",
            "OPENCODE_CONFIG",
            "EXA_API_KEY",
            "OPENCODE_API_KEY",
        ):
            self.assertNotIn(key, env)
        self.assertEqual(env["XDG_CONFIG_HOME"], "/tmp/owned/config")
        self.assertEqual(env["XDG_DATA_HOME"], "/tmp/owned/data")
        self.assertEqual(env["OPENCODE_WEBSEARCH_PROVIDER"], "exa")
        self.assertEqual(env["OPENCODE_DISABLE_EXTERNAL_SKILLS"], "true")
        self.assertEqual(env["OPENCODE_TEST_HOME"], "/tmp/owned")

    def test_rejects_unrequested_model_or_unbounded_runtime(self) -> None:
        """Given a configured local research service,
        When the configuration specifies an unapproved model or unbounded runtime,
        Then validation rejects it.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L61-L69
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            for config in (
                {"model": "opencode/paid-model"},
                {"max_steps": 100},
                {"timeout_seconds": 0},
                {"enabled": "yes"},
                {"credentials_file": " "},
                {"credentials_file": 123},
                [],
            ):
                path.write_text(json.dumps(config))
                with self.subTest(config=config), self.assertRaises(ResearchError):
                    load_settings(path)

    def test_result_requires_real_completed_web_tool_and_matching_model(self) -> None:
        """Given a configured local research service,
        When an answer claims a search was completed,
        Then acceptance requires matching model and completed web-tool evidence.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L71-L79
        """
        self.assertEqual(
            research_result(result_message(), tool_messages())["sources"][0]["url"],
            "https://ratatui.rs/",
        )
        for messages in ([], tool_messages(status="error"), tool_messages(tool="bash")):
            with self.subTest(messages=messages), self.assertRaises(ResearchError):
                research_result(result_message(), messages)
        reply = result_message()
        reply["info"]["modelID"] = "another-model"
        with self.assertRaises(ResearchError):
            research_result(reply, tool_messages())

    def test_rejects_credentials_in_source_links(self) -> None:
        """Given a configured local research service,
        When a source link includes credentials,
        Then the link is rejected.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L81-L89
        """
        self.assertIsNone(public_url("https://user:secret@example.com/"))
        self.assertIsNone(public_url("file:///etc/passwd"))
        self.assertIsNone(public_url("https://example.com/\nsecret"))
        self.assertEqual(
            public_url("https://example.com/docs)."), "https://example.com/docs"
        )
        for url in (
            "http://localhost:8000/",
            "http://192.168.1.1/",
            "http://127.0.0.1/",
            "http://169.254.169.254/",
            "http://[::1]/",
            "https://router.local/",
            "http://2130706433/",
        ):
            with self.subTest(url=url):
                self.assertIsNone(public_url(url))

    def test_sources_must_come_from_web_tool_evidence(self) -> None:
        """Given a configured local research service,
        When a model lists sources absent from tool evidence,
        Then they cannot become verified sources.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L91-L93
        """
        result = research_result(
            result_message("Veja [inventado](https://inventado.example/)"),
            tool_messages(),
        )
        self.assertEqual([s["url"] for s in result["sources"]], ["https://ratatui.rs/"])

    def test_start_is_idempotent_and_shutdown_owns_only_its_process(self) -> None:
        """Given a configured local research service,
        When the service starts repeatedly and then closes,
        Then startup is idempotent and only its own process is stopped.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L95-L109
        """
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
