"""Behavior tests for tts."""

import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import requests
from xupon.voice_interaction.speech_output.playback import play_wav
from xupon.voice_interaction.speech_output.ports import Cancelled, VoiceError
from xupon.adapters.tts.elevenlabs.voice import ElevenLabsVoice, TTS_ENDPOINT
from xupon.adapters.auth.elevenlabs.credentials import load_api_key, validate_api_key
from xupon.storage.provider_details import failure_response
from tests.support.playback import wav, mock_audio


class ApiTests(unittest.TestCase):
    def test_enrollment_fixed_recording_is_reused_across_voice_instances(self) -> None:
        """Given a synthetic batch speech provider,
        When another instance requests a fixed enrollment prompt,
        Then the recording is reused across voice instances.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_tts.py#L45-L62
        """
        import asyncio
        from xupon.features.people.registration import NAME
        from xupon.adapters.tts.elevenlabs.streaming import ElevenStreamingVoice
        from xupon.adapters.tts.elevenlabs.voice import load_voice_config
        from contextlib import chdir

        config = load_voice_config()
        with (
            tempfile.TemporaryDirectory() as directory,
            chdir(directory),
            patch(
                "xupon.adapters.tts.elevenlabs.voice.load_voice_config",
                return_value=config,
            ),
        ):
            with patch.object(
                ElevenLabsVoice, "_request", return_value=wav()
            ) as synthesize:
                for _ in range(2):
                    self.assertEqual(
                        ElevenLabsVoice().synthesize(NAME, threading.Event()), wav()
                    )

                async def play_stream():
                    voice = ElevenStreamingVoice(client=Mock())
                    return b"".join([chunk async for chunk in voice.fixed_prompt(NAME)])

                self.assertEqual(asyncio.run(play_stream()), b"\x01\x00" * 24000)
                self.assertEqual(synthesize.call_count, 1)
                ElevenLabsVoice().synthesize("Seu nome é Ana Souza.", threading.Event())
                self.assertEqual(len(list(Path(directory).rglob("*.wav"))), 1)

    @patch(
        "xupon.adapters.tts.elevenlabs.voice.load_api_key",
        return_value="private-eleven-key",
    )
    @patch("xupon.adapters.tts.elevenlabs.voice.requests.post")
    def test_uses_selected_voice_and_model_with_private_header_and_original_pcm(
        self, post: Mock, auth: Mock
    ) -> None:
        """Given a synthetic batch speech provider,
        When a spoken reply is submitted,
        Then the request uses the selected model and voice, a private key header and the expected PCM format.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_tts.py#L66-L83
        """
        mock_audio(post)
        config = json.loads(Path("config/tts.json").read_text())
        self.assertEqual(ElevenLabsVoice().synthesize("647.", threading.Event()), wav())
        self.assertEqual(post.call_args.args[0], TTS_ENDPOINT + config["voice_id"])
        args = post.call_args.kwargs
        self.assertEqual(
            args["json"],
            {
                "text": f"[{config['base_direction']}] 647.",
                "model_id": "eleven_v4",
                "language_code": "pt",
                "voice_settings": {"stability": 0.5},
            },
        )
        self.assertEqual(args["headers"]["xi-api-key"], "private-eleven-key")
        self.assertNotIn("private-eleven-key", json.dumps(args["json"]))
        self.assertNotIn("Authorization", args["headers"])
        self.assertEqual(args["params"], {"output_format": "wav_24000"})
        self.assertFalse(args["allow_redirects"])
        self.assertTrue(args["stream"])
        auth.assert_called_once()
        post.assert_called_once()

    @patch(
        "xupon.adapters.tts.elevenlabs.voice.load_api_key", return_value="private-key"
    )
    @patch("xupon.adapters.tts.elevenlabs.voice.requests.post")
    def test_personality_reactions_use_eleven_audio_tags_in_one_request(
        self, post: Mock, _auth: Mock
    ) -> None:
        """Given a synthetic batch speech provider,
        When an answer contains personality reactions,
        Then native audio tags are sent in a single synthesis request.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_tts.py#L87-L98
        """
        mock_audio(post)
        ElevenLabsVoice().synthesize(
            "[proclamacao] Eu sou Xupon! [ofendido] Botzinho? [risada] [normal] Certo.",
            threading.Event(),
        )
        payload = post.call_args.kwargs["json"]
        self.assertIn(
            "[proud, grandiose, projecting with rising emphasis]", payload["text"]
        )
        self.assertIn(
            "[indignant, quick, higher pitched, clipped consonants]", payload["text"]
        )
        self.assertIn("[chuckles]", payload["text"])
        self.assertIn("[neutral tone]", payload["text"])
        self.assertNotIn("[proclamacao]", payload["text"])
        self.assertNotIn("speech_metadata", payload)
        self.assertNotIn("Fenrir", json.dumps(payload))
        post.assert_called_once()

    @patch("xupon.adapters.tts.elevenlabs.voice.load_api_key")
    @patch("xupon.adapters.tts.elevenlabs.voice.requests.post")
    def test_empty_oversize_and_control_only_answers_do_not_authenticate_or_bill(
        self, post: Mock, auth: Mock
    ) -> None:
        """Given a synthetic batch speech provider,
        When the text is empty, oversized or contains only controls,
        Then no authentication or billing occurs.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_tts.py#L102-L107
        """
        for text in ("", "[espanto] [normal]", "[risada] [suspiro]", "é" * 2001):
            with self.assertRaises(VoiceError):
                ElevenLabsVoice().synthesize(text, threading.Event())
        auth.assert_not_called()
        post.assert_not_called()

    @patch(
        "xupon.adapters.tts.elevenlabs.voice.load_api_key", return_value="secret-key"
    )
    @patch("xupon.adapters.tts.elevenlabs.voice.requests.post")
    def test_http_errors_and_timeouts_never_expose_secrets_or_retry(
        self, post: Mock, _auth: Mock
    ) -> None:
        """Given a synthetic batch speech provider,
        When HTTP fails or times out,
        Then the diagnostic keeps the response and masks credentials without retrying.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_tts.py#L111-L126
        """
        for status in (302, 400, 401, 402, 403, 404, 422, 429, 500):
            post.reset_mock()
            http = mock_audio(post)
            http.status_code = status
            http.iter_content.return_value = [
                b'{"message":"Speech rejected","api_key":"secret-key"}'
            ]
            with self.assertRaises(VoiceError) as error:
                ElevenLabsVoice().synthesize("Olá.", threading.Event())
            self.assertNotIn("secret-key", str(error.exception))
            self.assertEqual(
                failure_response(error.exception),
                {
                    "reason": "http_error",
                    "http_status": status,
                    "body": {"message": "Speech rejected", "api_key": "[REDACTED]"},
                },
            )
            http.iter_content.assert_called_once()
            http.json.assert_not_called()
            post.assert_called_once()
        for exception in (
            requests.Timeout("secret-key"),
            requests.ConnectionError("secret-key"),
        ):
            post.side_effect = exception
            with self.assertRaises(VoiceError) as error:
                ElevenLabsVoice().synthesize("Olá.", threading.Event())
            self.assertNotIn("secret-key", str(error.exception))

    @patch(
        "xupon.adapters.tts.elevenlabs.voice.load_api_key", return_value="private-key"
    )
    @patch("xupon.adapters.tts.elevenlabs.voice.requests.post")
    def test_cancel_before_request_and_during_audio_transfer(
        self, post: Mock, auth: Mock
    ) -> None:
        """Given a synthetic batch speech provider,
        When cancellation occurs before the request or during transfer,
        Then no completed audio proceeds to playback.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_tts.py#L130-L155
        """
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaises(Cancelled):
            ElevenLabsVoice().synthesize("Olá.", cancelled)
        auth.assert_not_called()
        post.assert_not_called()
        cancelled.clear()

        def authenticate(_config):
            cancelled.set()
            return "private-key"

        auth.side_effect = authenticate
        with self.assertRaises(Cancelled):
            ElevenLabsVoice().synthesize("Olá.", cancelled)
        post.assert_not_called()
        cancelled.clear()
        auth.side_effect = None
        http = mock_audio(post)

        def chunks():
            yield wav()[:44]
            cancelled.set()
            yield wav()[44:]

        http.iter_content.return_value = chunks()
        with self.assertRaises(Cancelled):
            ElevenLabsVoice().synthesize("Olá.", cancelled)
        post.return_value.__exit__.assert_called_once()

    @patch(
        "xupon.adapters.tts.elevenlabs.voice.load_api_key", return_value="private-key"
    )
    @patch("xupon.adapters.tts.elevenlabs.voice.requests.post")
    def test_invalid_or_excessive_audio_is_never_played(
        self, post: Mock, _auth: Mock
    ) -> None:
        """Given a synthetic batch speech provider,
        When audio is invalid or excessive,
        Then the player never receives it.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_tts.py#L159-L167
        """
        for data in (
            b"",
            b"{error: secret}",
            wav()[:-2],
            wav() + b"extra",
            wav(16000),
            wav(channels=2),
        ):
            mock_audio(post, data)
            with self.assertRaises(VoiceError):
                ElevenLabsVoice().synthesize("Olá.", threading.Event())
        http = mock_audio(post)
        http.iter_content.return_value = [wav(), wav()]
        with (
            patch(
                "xupon.adapters.tts.elevenlabs.voice.MAX_AUDIO_BYTES", len(wav()) + 2
            ),
            self.assertRaises(VoiceError),
        ):
            ElevenLabsVoice().synthesize("Olá.", threading.Event())

    @patch("xupon.adapters.tts.elevenlabs.voice.load_api_key")
    @patch("xupon.adapters.tts.elevenlabs.voice.requests.post")
    def test_invalid_profile_is_rejected_before_auth_or_billing(
        self, post: Mock, auth: Mock
    ) -> None:
        """Given a synthetic batch speech provider,
        When the configured voice profile is invalid,
        Then it fails before authentication or billing.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_tts.py#L171-L181
        """
        original = json.loads(Path("config/tts.json").read_text())
        invalid = [
            None,
            [],
            {},
            {**original, "provider": "gemini-developer-api"},
            {**original, "model": "unknown"},
            {**original, "voice_id": "../voice"},
            {**original, "language_code": "pt-BR"},
            {**original, "stability": True},
            {**original, "stability": 2},
            {**original, "base_direction": "[unsafe]"},
        ]
        for config in invalid:
            with (
                patch(
                    "xupon.adapters.tts.elevenlabs.voice.Path.read_text",
                    return_value=json.dumps(config),
                ),
                self.assertRaises(VoiceError),
            ):
                ElevenLabsVoice().synthesize("Olá.", threading.Event())
        auth.assert_not_called()
        post.assert_not_called()

    @patch.dict(os.environ, {}, clear=True)
    def test_key_file_and_environment_precedence_without_network_or_google_auth(
        self,
    ) -> None:
        """Given a synthetic batch speech provider,
        When a saved key and environment key are present,
        Then documented precedence is applied without network or Google authentication.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_tts.py#L184-L199
        """
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "key"
            config = {"api_key_file": str(path)}
            with self.assertRaisesRegex(VoiceError, "setup-elevenlabs"):
                load_api_key(config)
            path.write_text("file-private-key\n")
            self.assertEqual(load_api_key(config), "file-private-key")
            with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "env-private-key"}):
                self.assertEqual(load_api_key(config), "env-private-key")
            with (
                patch.dict(os.environ, {"ELEVENLABS_API_KEY": ""}),
                self.assertRaises(VoiceError),
            ):
                load_api_key(config)
            for key in ("", "short", "key with spaces", "x" * 4097, "não-ascii"):
                with self.assertRaises(VoiceError) as error:
                    validate_api_key(key)
                self.assertNotIn("file-private-key", str(error.exception))

    def test_native_player_receives_original_24khz_wav_without_linux_fallback(
        self,
    ) -> None:
        """Given a synthetic batch speech provider,
        When the native player is selected,
        Then the original 24 kHz WAV is delivered without a Linux fallback.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_tts.py#L201-L213
        """
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "voice.wav"
            path.write_bytes(wav())
            with patch(
                "xupon.voice_interaction.speech_output.playback.WindowsPlayback"
            ) as native:
                self.assertIs(play_wav(path, "windows"), native.return_value)
                native.assert_called_once_with(path, 1.0)
            with (
                patch(
                    "xupon.voice_interaction.speech_output.playback.resolve_playback_backend",
                    return_value="windows",
                ),
                patch(
                    "xupon.voice_interaction.speech_output.playback.WindowsPlayback",
                    side_effect=RuntimeError("device unavailable"),
                ),
                patch(
                    "xupon.voice_interaction.speech_output.playback.Playback"
                ) as linux,
            ):
                with self.assertRaisesRegex(RuntimeError, "device unavailable"):
                    play_wav(path)
                linux.assert_not_called()
