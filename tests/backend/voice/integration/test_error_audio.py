"""Behavior tests for error audio."""

from tests.support import CHECKOUT
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave
from xupon.bootstrap.regional import message, regional
from xupon.voice_interaction.speech_output.error_audio import (
    clip_directory,
    load_error_clip,
)


spec = importlib.util.spec_from_file_location(
    "generate_error_audio", CHECKOUT / "scripts/generate-error-audio.py"
)

generator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(generator)


def wav():
    stream = io.BytesIO()
    with wave.open(stream, "wb") as audio:
        audio.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\x01\x00" * 2400)
    return stream.getvalue()


class ErrorAudioTests(unittest.TestCase):
    def setUp(self):
        previous = Path.cwd()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.object(generator, "ROOT", self.root))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "XUPON_CONFIG_DIR": str(self.root / "config"),
                    "XUPON_UI_LANGUAGE": "en",
                    "XUPON_SPEECH_LANGUAGE": "en-US",
                },
            )
        )
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        regional.cache_clear()
        self.addCleanup(regional.cache_clear)

    def test_existing_portuguese_manifest_plays_offline_without_loading_provider_settings(
        self,
    ) -> None:
        """Given a local error-audio cache,
        When an existing Portuguese manifest is available offline,
        Then the clip plays without loading provider settings.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_error_audio.py#L43-L64
        """
        os.environ["XUPON_SPEECH_LANGUAGE"] = "pt-BR"
        regional.cache_clear()
        directory = clip_directory("pt-BR")
        directory.mkdir(parents=True)
        payload = wav()
        path = directory / "service-error.wav"
        path.write_bytes(payload)
        metadata = {
            "text": message("audio.error", spoken=True),
            "voice_id": "OriginalVoiceFixture",
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
        manifest = directory / "service-error.json"
        manifest.write_text(json.dumps(metadata))
        with (
            patch.object(generator, "load_voice_config", side_effect=AssertionError),
            patch.object(generator, "ElevenLabsVoice", side_effect=AssertionError),
        ):
            generator.main()
            self.assertEqual(load_error_clip()["path"], path)
        for key, value in [
            ("voice_id", ""),
            ("voice_id", "other-voice"),
            ("text", "different"),
            ("sha256", "../bad"),
        ]:
            manifest.write_text(json.dumps(dict(metadata, **{key: value})))
            self.assertIsNone(load_error_clip())
        path.write_bytes(b"invalid format")
        metadata["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest.write_text(json.dumps(metadata))
        self.assertIsNone(load_error_clip())

    def test_configured_voice_is_used_and_reused_until_the_profile_changes(
        self,
    ) -> None:
        """Given a local error-audio cache,
        When two requests use the same configured voice and then change profile,
        Then the original clip is reused only while the profile matches.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_error_audio.py#L66-L87
        """
        config = {"voice_id": "HouseholdVoice", "model": "configured-model"}
        directory = clip_directory("en-US")
        self.assertIsNone(load_error_clip(directory))
        with (
            patch.object(generator, "load_voice_config", return_value=config),
            patch.object(generator, "ElevenLabsVoice") as adapter,
        ):
            adapter.return_value._request.return_value = wav()
            generator.main()
            args = adapter.return_value._request.call_args.args
            self.assertEqual(args[0], message("audio.error", spoken=True))
            self.assertEqual(args[2]["voice_id"], "HouseholdVoice")
            self.assertEqual(args[2]["language_code"], "en")
            generator.main()
            self.assertEqual(adapter.return_value._request.call_count, 1)
            config["voice_id"] = "SecondVoice"
            generator.main()
            self.assertEqual(adapter.return_value._request.call_count, 2)
            self.assertEqual(load_error_clip(directory)["voice_id"], "SecondVoice")
        manifest = directory / "service-error.json"
        data = json.loads(manifest.read_text())
        for key, value in [
            ("version", True),
            ("language", "pt-BR"),
            ("sha256", "0" * 64),
        ]:
            manifest.write_text(json.dumps(dict(data, **{key: value})))
            self.assertIsNone(load_error_clip(directory))
