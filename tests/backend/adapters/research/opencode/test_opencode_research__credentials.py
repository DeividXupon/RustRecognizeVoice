"""Behavior tests for opencode research."""

import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
from xupon.adapters.research.opencode.client import (
    OpenCodeResearch,
    ResearchError,
    child_environment,
    load_console_auth,
    load_settings,
    write_console_auth,
)


class ConsoleCredentialsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.source = self.root / "native" / "opencode" / "auth.json"
        self.source.parent.mkdir(parents=True)
        self.environment = patch.dict(
            os.environ, {"XDG_DATA_HOME": str(self.root / "native")}, clear=True
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def save(self, data):
        self.source.write_text(json.dumps(data))

    def test_native_console_key_only_is_replicated_privately_and_removed_on_close(
        self,
    ) -> None:
        """Given an isolated research service with synthetic credentials,
        When a native console key is available,
        Then only that key is copied privately and removed on close.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L126-L143
        """
        self.save(
            {
                "opencode": {
                    "type": "api",
                    "key": "console-fake-key",
                    "unused": "private",
                },
                "openai": {"type": "oauth", "access": "other-provider-secret"},
            }
        )
        owned = self.root / "owned"
        owned.mkdir(mode=0o700)
        auth = load_console_auth()
        destination = write_console_auth(owned, auth)
        self.assertEqual(
            json.loads(destination.read_text()),
            {"opencode": {"type": "api", "key": "console-fake-key"}},
        )
        self.assertNotIn("other-provider-secret", destination.read_text())
        self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(destination.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(destination.parent.parent.stat().st_mode), 0o700)
        api = OpenCodeResearch({**load_settings(), "enabled": True})
        api._root = owned
        api.close()
        self.assertFalse(owned.exists())
        self.assertTrue(self.source.exists())

    def test_explicit_native_auth_path_is_supported(self) -> None:
        """Given an isolated research service with synthetic credentials,
        When an explicit native auth path is configured,
        Then credentials are read from that location.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L145-L151
        """
        self.save({"opencode": {"type": "api", "key": "another-fake-key"}})
        with patch.dict(os.environ, {"XDG_DATA_HOME": str(self.root / "empty")}):
            self.assertEqual(
                load_console_auth(str(self.source))["key"], "another-fake-key"
            )
        config_path = self.root / "research.json"
        config_path.write_text(json.dumps({"credentials_file": str(self.source)}))
        self.assertEqual(
            load_settings(config_path)["credentials_file"], str(self.source)
        )

    def test_environment_key_has_priority_and_is_not_forwarded_in_child_environment(
        self,
    ) -> None:
        """Given an isolated research service with synthetic credentials,
        When an environment key and native login coexist,
        Then the key takes precedence without entering the child's environment.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L153-L162
        """
        self.source.write_text("malformed-secret")
        with patch.dict(os.environ, {"OPENCODE_API_KEY": " env-fake-key "}):
            auth = load_console_auth()
            self.assertEqual(auth, {"type": "api", "key": "env-fake-key"})
            self.assertNotIn(
                "OPENCODE_API_KEY",
                child_environment(self.root / "owned", "password", {}),
            )
        for value in ("", "with spaces", "with\nnewline"):
            with (
                self.subTest(value=value),
                patch.dict(os.environ, {"OPENCODE_API_KEY": value}),
            ):
                with self.assertRaises(ResearchError):
                    load_console_auth()

    def test_valid_console_oauth_record_preserves_refresh_fields_and_account(
        self,
    ) -> None:
        """Given an isolated research service with synthetic credentials,
        When a valid console OAuth entry is copied,
        Then account and refresh fields are preserved.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L164-L169
        """
        self.save(
            {
                "opencode": {
                    "type": "oauth",
                    "access": "access-fake",
                    "refresh": "refresh-fake",
                    "expires": 1,
                    "accountId": "account-fake",
                    "irrelevant": "drop",
                }
            }
        )
        self.assertEqual(
            load_console_auth(),
            {
                "type": "oauth",
                "access": "access-fake",
                "refresh": "refresh-fake",
                "expires": 1,
                "accountId": "account-fake",
            },
        )

    def test_missing_console_record_never_uses_other_provider_credentials(self) -> None:
        """Given an isolated research service with synthetic credentials,
        When the console entry is absent,
        Then credentials for other providers are not substituted.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L171-L178
        """
        for records in (None, {}, {"openai": {"type": "api", "key": "other-secret"}}):
            if records is not None:
                self.save(records)
            with (
                self.subTest(records=records),
                self.assertRaises(ResearchError) as error,
            ):
                load_console_auth()
            self.assertIn("não foi encontrada", str(error.exception))
            self.assertNotIn("other-secret", str(error.exception))

    def test_malformed_oversized_and_incomplete_auth_is_sanitized(self) -> None:
        """Given an isolated research service with synthetic credentials,
        When auth data is malformed, incomplete or oversized,
        Then the public error omits sensitive contents.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L180-L194
        """
        for records in (
            [],
            {"opencode": "private-secret"},
            {"opencode": {"type": "api", "key": "bad private-secret"}},
            {"opencode": {"type": "api", "key": "private-secret\0"}},
            {"opencode": {"type": "oauth", "access": "private-secret"}},
            {
                "opencode": {
                    "type": "oauth",
                    "access": "fake",
                    "refresh": "fake",
                    "expires": float("nan"),
                }
            },
        ):
            self.save(records)
            with (
                self.subTest(records=records),
                self.assertRaises(ResearchError) as error,
            ):
                load_console_auth()
            self.assertNotIn("private-secret", str(error.exception))
        for raw in ("{private-secret", "private-secret" * 30000):
            self.source.write_text(raw)
            with self.assertRaises(ResearchError) as error:
                load_console_auth()
            self.assertNotIn("private-secret", str(error.exception))

    def test_start_loads_latest_console_record_and_failed_launch_removes_copy(
        self,
    ) -> None:
        """Given an isolated research service with synthetic credentials,
        When credentials change before launch and startup fails,
        Then the latest record is used and the temporary copy is removed.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L196-L228
        """
        self.save({"opencode": {"type": "api", "key": "old-fake-key"}})
        store = self.root / "sessions"
        api = OpenCodeResearch(
            {**load_settings(), "enabled": True, "session_directory": str(store)}
        )
        self.save({"opencode": {"type": "api", "key": "new-fake-key"}})
        observed = []
        launches = []

        def failed_launch(*args, **kwargs):
            auth_path = Path(kwargs["env"]["XDG_DATA_HOME"]) / "opencode/auth.json"
            observed.append(json.loads(auth_path.read_text()))
            launches.append(kwargs)
            raise OSError("private-secret failure")

        with (
            patch(
                "xupon.adapters.research.opencode.client.shutil.which",
                return_value="/fake/opencode",
            ),
            patch(
                "xupon.adapters.research.opencode.client.subprocess.Popen",
                side_effect=failed_launch,
            ),
        ):
            api._launch()
        self.assertEqual(
            observed, [{"opencode": {"type": "api", "key": "new-fake-key"}}]
        )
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

    def test_missing_auth_does_not_launch_an_unauthenticated_paid_model(self) -> None:
        """Given an isolated research service with synthetic credentials,
        When no credentials are available for a paid model,
        Then the service is not launched.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_opencode_research.py#L230-L238
        """
        api = OpenCodeResearch({**load_settings(), "enabled": True})
        with (
            patch(
                "xupon.adapters.research.opencode.client.shutil.which",
                return_value="/fake/opencode",
            ),
            patch("xupon.adapters.research.opencode.client.subprocess.Popen") as launch,
        ):
            api._launch()
        launch.assert_not_called()
        self.assertTrue(api._ready.is_set())
        self.assertIn("Console", api.issue)
        self.assertFalse(api._root.exists())
