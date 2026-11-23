import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import wave

from error_audio import TEXT, VOICE_ID, load_error_clip


class ErrorAudioTests(unittest.TestCase):
    def test_missing_changed_or_corrupt_clip_is_not_played(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            self.assertIsNone(load_error_clip(directory))
            path = directory / "service-error.wav"
            with wave.open(str(path), "wb") as audio:
                audio.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
                audio.writeframes(b"\x01\x00" * 2400)
            meta = dict(text=TEXT, voice_id=VOICE_ID,
                        sha256=hashlib.sha256(path.read_bytes()).hexdigest())
            manifest = directory / "service-error.json"
            manifest.write_text(json.dumps(meta))
            self.assertEqual(load_error_clip(directory)["path"], path)
            manifest.write_text(json.dumps(dict(meta, voice_id="other-voice")))
            self.assertIsNone(load_error_clip(directory))
            manifest.write_text(json.dumps(meta))
            path.write_bytes(b"broken")
            self.assertIsNone(load_error_clip(directory))
