"""Exercise the embedded LAN dashboard against synthetic audio and private settings."""

import json
import re
import shutil
from http.client import HTTPConnection
from urllib.parse import quote, urlsplit

from tests.support import CHECKOUT
from tests.support.terminal import Terminal
from tests.support.terminal_flow import TerminalJourney


class DashboardJourney(TerminalJourney):
    """Verify browser operations through the packaged application's public HTTP interface."""

    def test_configure_during_reply(self) -> None:
        """Given a fresh installation with synthetic audio, an active spoken reply and a separate Cloud SDK profile,
        When a browser selects Parakeet and Sherpa-ONNX during playback and configures cloud intent providers,
        Then settings apply after the reply, the active speech provider is visible, key values remain private,
        bundled provider marks are served as SVG, and Activity can hide generic startup logs.
        New personalities stay inactive until selected. The selected profile applies after playback.
        The research engine order, Exa mode and SearXNG address persist, and only provider key status reaches the browser.
        The replan budget accepts zero, rejects values above three and persists across restart.
        The terminal still shows the completed exchange after the worker restarts.
        Google is configured only after dashboard login. The CLI install endpoint requires
        explicit consent and reuses the existing CLI. The saved Piper provider and voice apply on restart.

        Source: docs/engineering/frontend-worker.md#local-web-dashboard
        """
        for path in (CHECKOUT / "config").glob("*.example.json"):
            shutil.copy(path, self.root / "config")
        (self.root / "fixture-search").touch()
        sdk_config = self.root / "separate-sdk-profile"
        sdk_config.mkdir()
        (sdk_config / "application_default_credentials.json").write_text("{}")
        self.env["CLOUDSDK_CONFIG"] = str(sdk_config)
        sdk = self.root / "gcloud"
        sdk.write_text(
            '#!/bin/sh\nprintf "%s\n" "https://accounts.google.com/o/oauth2/auth?fixture"\n'
            'read -r code\n[ "$code" = "demo-code" ] || exit 1\n'
            """echo '{"type":"authorized_user"}' > "$CLOUDSDK_CONFIG/application_default_credentials.json"\n"""
        )
        sdk.chmod(0o755)
        self.env["PATH"] = str(self.root) + ":" + self.env["PATH"]
        launcher = self.voice_python()
        with Terminal(
            [self.binary, "--python", str(launcher), "--pipeline", "streaming"],
            self.env,
            self.artifacts,
        ) as term:
            term.shows("FixtureSpeaker")
            screen = "\n".join(term.screen.display)
            match = re.search(r"http://[\d.]+:8765", screen)
            assert match is not None, screen
            url = match.group()
            address = urlsplit(url).netloc

            def request(
                path: str,
                body: dict[str, str] | None = None,
                origin: str = url,
                *,
                content_type: str | None = None,
            ) -> tuple[int, bytes]:
                """Open a new connection to the displayed LAN address, as a browser would."""
                client = HTTPConnection(address, timeout=3)
                try:
                    client.request(
                        "POST" if body is not None else "GET",
                        path,
                        json.dumps(body) if body is not None else None,
                        {"Origin": origin, "Content-Type": "application/json"},
                    )
                    response = client.getresponse()
                    if content_type:
                        self.assertEqual(
                            response.getheader("Content-Type"), content_type
                        )
                    if path == "/api/events":
                        return response.status, response.readline()
                    return response.status, response.read()
                finally:
                    client.close()

            self.assertIn(b"app.js", request("/")[1])
            for asset, brand in (
                ("groq", "Groq"),
                ("exa-color", "Exa"),
                ("searxng-color", "SearXNG"),
            ):
                with self.subTest(asset=asset):
                    status, raw = request(
                        f"/provider-icons/{asset}.svg", content_type="image/svg+xml"
                    )
                    self.assertEqual(status, 200, raw)
                    self.assertIn(f"<title>{brand}</title>".encode(), raw)
            status, raw = request("/api/sessions")
            self.assertEqual(status, 200, raw)
            self.assertEqual(json.loads(raw)["items"], [])
            status, raw = request("/api/settings")
            self.assertEqual(status, 200, raw)
            data = json.loads(raw)
            self.assertEqual(data["tts_provider"], "elevenlabs")
            self.assertFalse(data["key_configured"])
            self.assertFalse(data["google_configured"])
            self.assertFalse(data["groq_key_configured"])
            self.assertFalse(data["exa_key_configured"])
            self.assertFalse(data["openrouter_key_configured"])
            status, raw = request("/api/intent-models?provider=groq")
            self.assertEqual(status, 200, raw)
            self.assertIn(
                "openai/gpt-oss-20b",
                [model["id"] for model in json.loads(raw)["models"]],
            )
            self.assertEqual(request("/api/intent-models?provider=unknown")[0], 400)
            status, raw = request("/api/models?provider=gemini&capability=writer")
            self.assertEqual(status, 200, raw)
            self.assertIn(
                {
                    "id": "gemini-3.1-flash-lite",
                    "name": "Gemini 3.1 Flash-Lite",
                    "context_tokens": 1_048_576,
                },
                json.loads(raw)["models"],
            )
            self.assertEqual(data["values"]["llm"], "gemini")
            self.assertEqual(data["values"]["router"], "gemini")
            self.assertEqual(data["values"]["gemini_model"], "gemini-3.1-flash-lite")
            status, raw = request(
                "/api/settings", {"gemini_model": "gemini-3.5-flash-lite"}
            )
            self.assertEqual(status, 400, raw)
            self.assertEqual(json.loads(raw)["error"], "gemini_models_must_differ")
            self.assertEqual(
                data["values"]["kilo_router_model"],
                "baidu/ernie-5.5-flash-preview:free",
            )
            self.assertEqual(data["values"]["groq_router_model"], "openai/gpt-oss-20b")
            self.assertEqual(
                data["values"]["openrouter_router_model"],
                "baidu/ernie-5.5-flash-preview:free",
            )
            personality_path = "/api/personalities"
            status, raw = request(personality_path)
            self.assertEqual(status, 200, raw)
            self.assertEqual(json.loads(raw)["active_id"], "")
            self.assertEqual(json.loads(raw)["profiles"][0]["name"], "Xupon")
            status, raw = request(
                personality_path,
                {
                    "action": "save",
                    "id": "",
                    "name": "Fixture",
                    "text": "Two lines.\nLiteral {word}.",
                    "voice": "",
                },
            )
            self.assertEqual(status, 200, raw)
            saved_profile = json.loads(raw)
            self.assertIsNone(saved_profile["revision"])
            self.assertEqual(saved_profile["active_id"], "")
            app_script = request("/app.js")[1]
            self.assertIn(b"Provedor de inten", app_script)
            self.assertIn(b"UncloseAI (Parakeet V3)", app_script)
            self.assertIn(b'"Groq intent model"', app_script)
            self.assertIn(b'"OpenRouter intent model"', app_script)
            self.assertIn(b"CAM++ INT8", app_script)
            self.assertIn(b"Interaction flowchart", app_script)
            flow_bundle = re.search(rb"assets/turn-flow-[\w-]+\.js", app_script)
            assert flow_bundle is not None
            flow_status, flow_script = request("/" + flow_bundle.group().decode())
            self.assertEqual(flow_status, 200)
            self.assertIn(b"data-flow-node", flow_script)
            self.assertIn(b"200 requests per hour per IP", app_script)
            self.assertEqual(data["values"]["research_enabled"], "false")
            self.assertEqual(data["values"]["search_engines"], "ddgs,searxng")
            self.assertEqual(data["values"]["exa_model"], "lite")
            self.assertIn(["deep", "Deep"], data["exa_models"])
            self.assertEqual(request("/api/settings", {"exa_model": "unknown"})[0], 400)
            self.assertEqual(data["values"]["searxng_url"], "")
            self.assertEqual(data["values"]["conversation_initial_minutes"], "15")
            self.assertEqual(data["values"]["conversation_extension_minutes"], "15")
            self.assertEqual(data["values"]["max_replans"], "3")
            self.assertEqual(request("/api/settings", {"max_replans": "4"})[0], 400)
            self.assertEqual(
                request("/api/settings", {"stt": "google"}, "https://example.org")[0],
                403,
            )
            self.assertEqual(request("/api/settings", {"api_key": "!"})[0], 400)
            self.assertEqual(request("/api/settings", {"ui_language": "pt-BR"})[0], 400)
            (self.root / "start-input").touch()
            term.shows("The first phrase")
            term.until(
                "spoken reply visible on reconnect",
                lambda: b"The first phrase" in request("/api/events")[1],
            )
            self.assertIn(b"describe the sound", request("/api/events")[1])
            term.until(
                "persisted conversation sources",
                lambda: b"Public fixture source" in request("/api/conversation")[1],
            )
            session = json.loads(request("/api/sessions")[1])["items"][0]
            self.assertEqual(session["turn_count"], 1)
            self.assertTrue(session["active"])
            self.assertIn(b"Resumo da sess", request("/app.js")[1])
            turns = json.loads(request("/api/activity?kind=turn&limit=1")[1])["items"]
            self.assertEqual(len(turns), 1)
            logs_url = "/api/activity?kind=log"
            self.assertIn(b"worker_started", request(logs_url)[1])
            status, raw = request(logs_url + "&hide_generic_logs=1")
            self.assertEqual(status, 200, raw)
            self.assertNotIn(b"worker_started", raw)
            url_turn = "/api/turns/" + quote(turns[0]["id"], safe="")
            term.until(
                "engine fallback recorded", lambda: b"searxng" in request(url_turn)[1]
            )
            status, raw = request(url_turn)
            self.assertEqual(status, 200, raw)
            details = json.loads(raw)
            self.assertIn(
                {"operation": "search"},
                [call["diagnostics"] for call in details["providers"]],
            )
            self.assertEqual(
                [
                    (call["provider"], call["outcome"])
                    for call in details["providers"]
                    if call["capability"] == "research"
                ],
                [("ddgs", "error"), ("searxng", "done")],
            )
            self.assertEqual(details["sources"][0]["url"], "https://example.org/voice")
            self.assertNotIn(b"Fixture public query", raw)
            self.assertEqual(
                json.loads(request("/api/overview")[1])["stats"]["wakes"], 1
            )
            status, raw = request(
                personality_path, {"action": "activate", "id": saved_profile["id"]}
            )
            self.assertEqual(status, 200, raw)
            self.assertIsInstance(json.loads(raw)["revision"], int)
            term.until(
                "personality waiting for playback",
                lambda: b'"apply":"pending"' in request("/api/events")[1],
            )
            for endpoint in ("/api/agenda", "/api/people"):
                self.assertEqual(request(endpoint)[0], 200)

            status, raw = request(
                "/api/settings",
                {
                    "stt": "uncloseai",
                    "speaker_identification": "sherpa_onnx",
                    "research_enabled": "true",
                    "search_engines": "searxng,exa,ddgs",
                    "exa_model": "deep",
                    "exa_api_key": "fixture-exa-credential",
                    "searxng_url": "https://search.example.org",
                    "api_key": "fictional-key-for-test",
                    "llm": "kilo",
                    "router": "kilo",
                    "kilo_router_model": "vendor/intent",
                    "kilo_model": "vendor/replies:free",
                    "kilo_api_key": "fictional-kilo-key-for-test",
                    "max_replans": "0",
                },
            )
            self.assertEqual(status, 200, raw)
            term.until(
                "settings awaiting current interaction",
                lambda: b'"apply":"pending"' in request("/api/events")[1],
            )
            raw = request("/api/settings")[1]
            self.assertNotIn(b"fictional-key", raw)
            self.assertTrue(json.loads(raw)["key_configured"])
            self.assertNotIn(b"fictional-kilo-key", raw)
            self.assertNotIn(b"fixture-exa-credential", raw)
            configured = json.loads(raw)
            self.assertTrue(configured["kilo_key_configured"])
            self.assertEqual(configured["values"]["stt"], "uncloseai")
            self.assertEqual(
                configured["values"]["speaker_identification"], "sherpa_onnx"
            )
            self.assertEqual(configured["values"]["llm"], "kilo")
            self.assertEqual(configured["values"]["research_enabled"], "true")
            self.assertEqual(configured["values"]["search_engines"], "searxng,exa,ddgs")
            self.assertEqual(configured["values"]["exa_model"], "deep")
            self.assertTrue(configured["exa_key_configured"])
            exa_key = self.root / "data/dashboard/exa/api-key"
            self.assertEqual(exa_key.stat().st_mode & 0o777, 0o600)
            self.assertEqual(exa_key.read_text().strip(), "fixture-exa-credential")
            self.assertEqual(
                configured["values"]["searxng_url"], "https://search.example.org"
            )
            self.assertEqual(configured["values"]["router"], "kilo")
            self.assertEqual(configured["values"]["kilo_router_model"], "vendor/intent")
            self.assertEqual(configured["values"]["kilo_model"], "vendor/replies:free")
            (self.root / "release-writer").touch()
            term.shows("The final sentence arrived.")
            term.until(
                "next worker using saved configuration",
                lambda: b'"apply":"applied"' in request("/api/events")[1],
            )
            term.key(b"\x1b[H")
            term.shows("The final sentence arrived.")
            self.assertEqual(
                json.loads(request(personality_path)[1])["active_id"],
                saved_profile["id"],
            )
            self.assertEqual(
                json.loads(request("/api/settings")[1])["values"]["max_replans"], "0"
            )
            self.assertEqual(request("/api/settings", {"llm": "groq"})[0], 400)
            self.assertEqual(request("/api/settings", {"llm": "openrouter"})[0], 400)
            self.assertEqual(request("/api/settings", {"exa_api_key": ""})[0], 200)
            self.assertFalse(exa_key.exists())
            self.assertFalse(
                json.loads(request("/api/settings")[1])["exa_key_configured"]
            )
            for provider in ("groq", "openrouter", "openai", "claude"):
                credential = "anthropic" if provider == "claude" else provider
                model_field = f"{provider}_router_model"
                key_field = f"{credential}_api_key"
                model = (
                    "fixture-intent"
                    if provider in ("claude", "openai")
                    else "fixture/intent:free"
                )
                key = f"fixture-{provider}-credential"
                status, raw = request(
                    "/api/settings",
                    {"router": provider, model_field: model, key_field: key},
                )
                self.assertEqual(status, 200, raw)
                raw = request("/api/settings")[1]
                self.assertNotIn(key.encode(), raw)
                configured = json.loads(raw)
                self.assertTrue(configured[f"{credential}_key_configured"])
                self.assertEqual(configured["values"]["router"], provider)
                self.assertEqual(configured["values"][model_field], model)
                self.assertEqual(configured["values"]["llm"], "kilo")
                key_file = self.root / "data/dashboard" / credential / "api-key"
                self.assertEqual(key_file.read_text().strip(), key)
                self.assertEqual(key_file.stat().st_mode & 0o777, 0o600)
                status, raw = request("/api/settings", {key_field: "invalid key"})
                self.assertEqual(status, 400, raw)
                self.assertEqual(json.loads(raw)["error"], "invalid_provider_key")
                self.assertEqual(request("/api/settings", {key_field: ""})[0], 200)
                self.assertFalse(key_file.exists())
                self.assertFalse(
                    json.loads(request("/api/settings")[1])[
                        f"{credential}_key_configured"
                    ]
                )
            term.until(
                "latest intent settings applied",
                lambda: (
                    json.loads(request("/api/settings")[1])["revisions"][0]["state"]
                    == "applied"
                ),
            )
            self.assertEqual(request("/api/google/install", {})[0], 400)
            status, raw = request("/api/google/install", {"consent": "yes"})
            self.assertEqual(status, 200, raw)
            self.assertEqual(json.loads(raw)["status"], "ready")
            self.assertEqual(
                json.loads(request("/api/google/install")[1])["status"], "ready"
            )
            self.assertFalse((self.root / ".runtime/google-cloud-cli").exists())
            first = json.loads(request("/api/google/start", {})[1])
            self.assertEqual(
                request("/api/google/cancel", {"flow": first["flow"]})[0], 200
            )
            stale = request(
                "/api/google/finish", {"flow": first["flow"], "code": "demo-code"}
            )
            self.assertEqual(json.loads(stale[1])["error"], "google_expired")
            second = json.loads(request("/api/google/start", {})[1])
            self.assertEqual(
                request(
                    "/api/google/finish", {"flow": second["flow"], "code": "demo-code"}
                )[0],
                200,
            )
            self.assertTrue(
                json.loads(request("/api/settings")[1])["google_configured"]
            )
            self.assertTrue(
                (
                    self.root
                    / "data/dashboard/google/application_default_credentials.json"
                ).is_file()
            )
            (self.root / "fail-next-start").touch()
            self.assertEqual(request("/api/settings", {"units": "imperial"})[0], 200)
            term.until(
                "restart failure remains repairable",
                lambda: b'"apply":"failed"' in request("/api/events")[1],
            )
            (self.root / "fail-next-start").unlink()
            self.assertEqual(request("/api/settings", {"units": "metric"})[0], 200)
            term.until(
                "voice recovered from dashboard",
                lambda: b'"apply":"applied"' in request("/api/events")[1],
            )
            term.until(
                "the current revision applied in SQLite",
                lambda: (
                    json.loads(request("/api/settings")[1])["revisions"][0]["state"]
                    == "applied"
                ),
            )
            status, raw = request(
                "/api/settings",
                {"tts_provider": "piper", "piper_voice": "pt_BR-faber-medium"},
            )
            self.assertEqual(status, 200, raw)
            revision = json.loads(raw)["revision"]

            def piper_applied() -> bool:
                """Confirm that the dashboard stores and applies the synthesizer revision."""
                data = json.loads(request("/api/settings")[1])
                latest = data["revisions"][0]
                return bool(
                    data["tts_provider"] == "piper"
                    and data["values"]["piper_voice"] == "pt_BR-faber-medium"
                    and latest["id"] == revision
                    and latest["state"] == "applied"
                )

            term.until("Piper selection applied in SQLite", piper_applied)
            term.quit()
            for name in ("worker.log", "audio-host.log", "pipeline-metrics.jsonl"):
                self.assertFalse((self.root / "logs" / name).exists())
