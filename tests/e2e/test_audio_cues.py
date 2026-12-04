"""Verify preview generation and provider-specific caching through packaged HTTP."""

import base64
import json
import shlex
import sys
from collections import Counter
from http.client import HTTPConnection
from pathlib import Path
from typing import cast

from tests.support.terminal import Terminal
from tests.support.terminal_flow import TerminalJourney

SYNTHESIS_FIXTURE = """
import io
import wave
from pathlib import Path
from xupon.bootstrap import dashboard, dashboard_audio

def synthesize(provider, script):
    with Path('cue-generations').open('a', encoding='utf-8') as log:
        log.write(provider + '\\n')
    data = io.BytesIO()
    with wave.open(data, 'wb') as wav:
        wav.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
        wav.writeframes(b'\\0\\0' * 2400)
    return data.getvalue()

dashboard_audio.synthesize_cue = synthesize
dashboard.main()
"""


class AudioCueJourney(TerminalJourney):
    """Exercise the audio catalog against one disposable installation."""

    def fixture_python(self) -> Path:
        """Use a deterministic speech provider only in the dashboard process."""
        launcher = self.voice_python()
        original = launcher.read_text()
        fixture = self.root / "fixture-cue-dashboard.py"
        fixture.write_text(SYNTHESIS_FIXTURE)
        launcher.write_text(
            '#!/bin/sh\nif [ "$3" = xupon.bootstrap.dashboard ]; then\n'
            f'exec {shlex.quote(sys.executable)} {shlex.quote(str(fixture))} "$@"\nfi\n'
            + original.removeprefix("#!/bin/sh\n")
        )
        return launcher

    def test_generate_and_reuse_audio_cues_by_voice_provider(self) -> None:
        """Given a fresh dashboard and a private legacy catalog with synthetic speech output,
        When a browser previews and copies the built-in profile and edits private profiles,
        Then the default is available on a fresh install and stays intact, personal cues
        remain available, and edits and previews respect profile and voice boundaries.

        Source: docs/engineering/frontend-worker.md#local-web-dashboard
        """

        def request(
            suffix: str = "", body: dict[str, str] | None = None
        ) -> tuple[int, dict[str, object]]:
            """Send an origin-matched catalog or play request and read the response."""
            client = HTTPConnection("127.0.0.1", 8765, timeout=10)
            try:
                client.request(
                    "POST" if body else "GET",
                    "/api/audio-cues" + suffix,
                    json.dumps(body) if body else None,
                    {
                        "Origin": "http://127.0.0.1:8765",
                        "Content-Type": "application/json",
                    },
                )
                response = client.getresponse()
                return response.status, cast(
                    dict[str, object], json.loads(response.read())
                )
            finally:
                client.close()

        command = [
            self.binary,
            "--python",
            str(self.fixture_python()),
            "--pipeline",
            "streaming",
            "--no-transcription",
        ]
        with Terminal(command, self.env, self.artifacts) as terminal:
            terminal.shows("FixtureSpeaker")
            status, catalog = request()
            self.assertEqual(status, 200, catalog)
            self.assertEqual(catalog["primary"], "elevenlabs")
            self.assertEqual(catalog["profile"], "default")
            self.assertEqual(
                catalog["profiles"],
                [{"id": "default", "name": "Xupon default", "built_in": True}],
            )
            default_cues = cast(list[dict[str, object]], catalog["cues"])
            self.assertEqual(
                Counter(cue["group"] for cue in default_cues),
                {
                    "waiting": 6,
                    "listening": 4,
                    "research": 4,
                    "research_loop": 1,
                    "research_found": 4,
                    "farewell_answered": 4,
                    "farewell_incomplete": 4,
                    "error": 4,
                },
            )
            self.assertEqual(
                [cue["id"] for cue in default_cues if cue["generated"]],
                ["soft-research-tone"],
            )
            status, ambient = request(
                "/play", {"id": "soft-research-tone", "provider": "openai"}
            )
            self.assertEqual(status, 200, ambient)
            self.assertTrue(base64.b64decode(str(ambient["audio"])).startswith(b"RIFF"))
            self.assertFalse((self.root / "cue-generations").exists())
            for action in ("delete_profile", "delete_cue"):
                self.assertEqual(
                    request(
                        body={
                            "action": action,
                            "profile": "default",
                            "id": "wait-moment",
                        }
                    ),
                    (400, {"error": "audio_cue_profile_read_only"}),
                )
            legacy = self.root / "config/waiting-audio.en.json"
            legacy.write_text(
                json.dumps(
                    {
                        "enabled": True,
                        "delay_ms": 1000,
                        "directory": "data/waiting-audio",
                        "presets": [
                            {
                                "id": "legacy-cue",
                                "label": "One moment",
                                "script": "One moment",
                            }
                        ],
                    }
                )
            )
            _, catalog = request()
            self.assertEqual(catalog["profile"], "personal")
            entries = cast(list[dict[str, object]], catalog["cues"])
            self.assertEqual(len(entries), 1)
            cue = str(entries[0]["id"])
            self.assertEqual(entries[0]["group"], "waiting")
            self.assertFalse(entries[0]["generated"])
            self.assertEqual(
                request("/play", {"id": "unknown", "provider": "openai"})[0], 400
            )
            self.assertEqual(
                request("/play", {"id": cue, "provider": "unknown"})[0], 400
            )
            for provider in ("elevenlabs", "piper", "openai"):
                status, current = request(f"?provider={provider}")
                self.assertEqual(status, 200, current)
                self.assertFalse(
                    cast(list[dict[str, object]], current["cues"])[0]["generated"]
                )
                params = {"id": cue, "provider": provider}
                status, played = request("/play", params)
                self.assertEqual(status, 200, played)
                self.assertTrue(
                    base64.b64decode(str(played["audio"])).startswith(b"RIFF")
                )
                self.assertEqual(request("/play", params), (200, played))
                _, updated = request(f"?provider={provider}")
                self.assertTrue(
                    cast(list[dict[str, object]], updated["cues"])[0]["generated"]
                )
            self.assertEqual(
                (self.root / "cue-generations").read_text().splitlines(),
                ["elevenlabs", "piper", "openai"],
            )
            status, new = request(body={"action": "create_profile", "name": "Office"})
            self.assertEqual(status, 200, new)
            ident = str(new["profile"])
            self.assertNotEqual(ident, "personal")
            self.assertEqual(new["cues"], [])
            status, created = request(
                body={
                    "action": "save_cue",
                    "profile": ident,
                    "group": "waiting",
                    "script": "One moment",
                }
            )
            self.assertEqual(status, 200, created)
            cue_id = str(cast(list[dict[str, object]], created["cues"])[0]["id"])
            self.assertEqual(
                request("/play", {"id": cue_id, "profile": ident, "provider": "piper"})[
                    0
                ],
                200,
            )
            status, edited = request(
                body={
                    "action": "save_cue",
                    "profile": ident,
                    "id": cue_id,
                    "group": "waiting",
                    "script": "Please wait",
                    "provider": "piper",
                }
            )
            self.assertEqual(status, 200, edited)
            self.assertEqual(
                cast(list[dict[str, object]], edited["cues"])[0]["text"], "Please wait"
            )
            self.assertFalse(
                cast(list[dict[str, object]], edited["cues"])[0]["generated"]
            )
            status, removed = request(
                body={"action": "delete_cue", "profile": ident, "id": cue_id}
            )
            self.assertEqual(status, 200, removed)
            self.assertEqual(removed["cues"], [])
            status, restored = request(
                body={"action": "delete_profile", "profile": ident}
            )
            self.assertEqual(status, 200, restored)
            self.assertEqual(restored["profile"], "personal")
            self.assertTrue(
                cast(list[dict[str, object]], restored["cues"])[0]["generated"]
            )
            status, copied = request(
                body={
                    "action": "copy_profile",
                    "profile": "default",
                    "name": "Public cue copy",
                }
            )
            self.assertEqual(status, 200, copied)
            self.assertEqual(copied["cues"], default_cues)
            copied_id = str(copied["profile"])
            status, customized = request(
                body={"action": "delete_cue", "profile": copied_id, "id": "wait-moment"}
            )
            self.assertEqual(status, 200, customized)
            self.assertEqual(
                customized["cues"],
                [cue for cue in default_cues if cue["id"] != "wait-moment"],
            )
            status, original = request(
                body={"action": "select_profile", "profile": "default"}
            )
            self.assertEqual(status, 200, original)
            self.assertEqual(original["cues"], default_cues)
            terminal.quit()
