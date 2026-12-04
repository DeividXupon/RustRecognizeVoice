"""Manage detector models through the packaged dashboard's browser boundary."""

import json
import shutil
import sys
from http.client import HTTPConnection

from tests.support import CHECKOUT
from tests.support.terminal import Terminal
from tests.support.terminal_flow import TerminalJourney


class WakeModelsJourney(TerminalJourney):
    """Exercise model upload and selection against a disposable installation."""

    def test_select_and_upload_wake_models(self) -> None:
        """Given a fresh installation with the two bundled classifiers,
        When a browser uploads a classifier and selects it or a built-in entry,
        Then the host reports the 0.75 Xupon default and classifier metrics, stores valid uploads, and applies saved
        selections and thresholds. Unknown models and invalid thresholds leave settings intact.

        Source: docs/engineering/frontend-worker.md#local-web-dashboard
        """
        origin = "http://127.0.0.1:8765"
        shared = self.root / "models"
        shared.mkdir()
        for filename in ("melspectrogram.onnx", "embedding_model.onnx"):
            shutil.copyfile(CHECKOUT / "models" / filename, shared / filename)

        def request(
            path: str, body: bytes | None = None, kind: str = "application/json"
        ) -> tuple[int, dict[str, object]]:
            """Send file bytes and selection requests over same-origin HTTP."""
            client = HTTPConnection("127.0.0.1", 8765, timeout=20)
            try:
                client.request(
                    "POST" if body is not None else "GET",
                    "/api/wake-models" + path,
                    body,
                    {"Origin": origin, "Content-Type": kind},
                )
                response = client.getresponse()
                data = response.read()
                return response.status, json.loads(data) if data else {}
            finally:
                client.close()

        with Terminal(
            [
                self.binary,
                "--python",
                sys.executable,
                "--pipeline",
                "streaming",
                "--no-transcription",
            ],
            self.env,
            self.artifacts,
        ) as term:
            term.shows("FixtureSpeaker")
            status, catalog = request("")
            self.assertEqual(status, 200, catalog)
            self.assertEqual(catalog["active_id"], "xupon")
            entries = catalog["models"]
            assert isinstance(entries, list)
            self.assertEqual(
                [model["id"] for model in entries], ["xupon", "hey-jarvis"]
            )
            self.assertEqual([model["threshold"] for model in entries], [0.75, 0.5])
            term.shows("/ 0.750000")
            self.assertEqual(
                entries[0]["metrics"],
                {"bytes": 822823, "parameters": 205313, "macs": 204864},
            )
            self.assertEqual(
                entries[1]["metrics"],
                {"bytes": 1271370, "parameters": 316738, "macs": 315584},
            )

            upload = "/upload?name=Office%20Assistant&filename=classifier.onnx"
            status, error = request(upload, b"invalid onnx", "application/octet-stream")
            self.assertEqual((status, error["error"]), (400, "wake_invalid_model"))
            self.assertEqual(request("")[1], catalog)

            model = (
                CHECKOUT / "backend/xupon/assets/wake/hey_jarvis_v0.1.onnx"
            ).read_bytes()
            status, uploaded = request(upload, model, "application/octet-stream")
            self.assertEqual(status, 200, uploaded)
            ident = uploaded["id"]
            uploaded_entries = uploaded["models"]
            assert isinstance(uploaded_entries, list)
            self.assertEqual(uploaded_entries[-1]["metrics"], entries[1]["metrics"])
            self.assertEqual(uploaded["active_id"], "xupon")
            self.assertEqual(
                request(upload, model, "application/octet-stream"), (200, uploaded)
            )
            self.assertEqual(
                (self.root / f"data/wake-models/{ident}.onnx").read_bytes(), model
            )

            status, saved = request("", b'{"id":"hey-jarvis","threshold":"0.7"}')
            self.assertEqual(status, 200, saved)
            self.assertIsNone(saved["revision"])
            self.assertEqual(saved["active_id"], "xupon")
            status, error = request("", b'{"id":"hey-jarvis","threshold":"NaN"}')
            self.assertEqual((status, error["error"]), (400, "wake_invalid_threshold"))

            (self.root / "start-input").touch()
            for selected, label in [
                ("hey-jarvis", "Hey Jarvis"),
                (ident, "Office Assistant"),
            ]:
                status, updated = request("", json.dumps({"id": selected}).encode())
                self.assertEqual(status, 200, updated)
                self.assertIsInstance(updated["revision"], int)
                term.shows(label)
                if selected == "hey-jarvis":
                    term.shows("/ 0.700000")
                self.assertEqual(request("")[1]["active_id"], selected)
            status, saved = request(
                "", json.dumps({"id": ident, "threshold": "0.625"}).encode()
            )
            self.assertEqual(status, 200, saved)
            self.assertIsInstance(saved["revision"], int)
            term.shows("/ 0.625000")
            status, error = request("", b'{"id":"../other"}')
            self.assertEqual((status, error["error"]), (400, "wake_model_missing"))
            self.assertEqual(request("")[1]["active_id"], ident)
            term.quit()
