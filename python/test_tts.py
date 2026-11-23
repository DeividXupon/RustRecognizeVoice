import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import wave

import requests

from playback import AudioEnvelope, PlaybackError, WindowsPlayback, play_wav
from tts import (Cancelled, ElevenLabsVoice, TTS_ENDPOINT, VoiceError, VoiceWorker,
                 load_api_key, validate_api_key, validate_wav)


def wav(rate=24000, channels=1):
    data = io.BytesIO()
    with wave.open(data, "wb") as writer:
        writer.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        writer.writeframes(b"\x01\x00" * rate * channels)
    return data.getvalue()


def wait_until(predicate):
    deadline = time.monotonic() + 2
    while not predicate() and time.monotonic() < deadline:
        time.sleep(.005)
    return predicate()


def mock_audio(post, audio=None):
    http = post.return_value.__enter__.return_value
    http.status_code = 200
    http.iter_content.return_value = [wav() if audio is None else audio]
    return http


class ApiTests(unittest.TestCase):
    @patch("tts.load_api_key", return_value="private-eleven-key")
    @patch("tts.requests.post")
    def test_uses_selected_voice_and_model_with_private_header_and_original_pcm(self, post, auth):
        mock_audio(post)
        config = json.loads(Path("config/tts.json").read_text())
        self.assertEqual(ElevenLabsVoice().synthesize("647.", threading.Event()), wav())
        self.assertEqual(post.call_args.args[0], TTS_ENDPOINT + config["voice_id"])
        args = post.call_args.kwargs
        self.assertEqual(args["json"], {
            "text": f"[{config['base_direction']}] 647.", "model_id": "eleven_v4",
            "language_code": "pt", "voice_settings": {"stability": 0.5},
        })
        self.assertEqual(args["headers"]["xi-api-key"], "private-eleven-key")
        self.assertNotIn("private-eleven-key", json.dumps(args["json"]))
        self.assertNotIn("Authorization", args["headers"])
        self.assertEqual(args["params"], {"output_format": "wav_24000"})
        self.assertFalse(args["allow_redirects"])
        self.assertTrue(args["stream"])
        auth.assert_called_once()
        post.assert_called_once()

    @patch("tts.load_api_key", return_value="private-key")
    @patch("tts.requests.post")
    def test_personality_reactions_use_eleven_audio_tags_in_one_request(self, post, _auth):
        mock_audio(post)
        ElevenLabsVoice().synthesize("[proclamacao] Eu sou Xupon! [ofendido] Botzinho? [risada] [normal] Certo.", threading.Event())
        payload = post.call_args.kwargs["json"]
        self.assertIn("[proud, grandiose, projecting with rising emphasis]", payload["text"])
        self.assertIn("[indignant, quick, higher pitched, clipped consonants]", payload["text"])
        self.assertIn("[chuckles]", payload["text"])
        self.assertIn("[neutral tone]", payload["text"])
        self.assertNotIn("[proclamacao]", payload["text"])
        self.assertNotIn("speech_metadata", payload)
        self.assertNotIn("Fenrir", json.dumps(payload))
        post.assert_called_once()

    @patch("tts.load_api_key")
    @patch("tts.requests.post")
    def test_empty_oversize_and_control_only_answers_do_not_authenticate_or_bill(self, post, auth):
        for text in ("", "[espanto] [normal]", "[risada] [suspiro]", "é" * 2001):
            with self.assertRaises(VoiceError):
                ElevenLabsVoice().synthesize(text, threading.Event())
        auth.assert_not_called()
        post.assert_not_called()

    @patch("tts.load_api_key", return_value="secret-key")
    @patch("tts.requests.post")
    def test_http_errors_and_timeouts_never_expose_secrets_or_retry(self, post, _auth):
        for status in (302, 400, 401, 402, 403, 404, 422, 429, 500):
            post.reset_mock()
            http = mock_audio(post)
            http.status_code = status
            with self.assertRaises(VoiceError) as error:
                ElevenLabsVoice().synthesize("Olá.", threading.Event())
            self.assertNotIn("secret-key", str(error.exception))
            http.iter_content.assert_not_called()
            http.json.assert_not_called()
            post.assert_called_once()
        for exception in (requests.Timeout("secret-key"), requests.ConnectionError("secret-key")):
            post.side_effect = exception
            with self.assertRaises(VoiceError) as error:
                ElevenLabsVoice().synthesize("Olá.", threading.Event())
            self.assertNotIn("secret-key", str(error.exception))

    @patch("tts.load_api_key", return_value="private-key")
    @patch("tts.requests.post")
    def test_cancel_before_request_and_during_audio_transfer(self, post, auth):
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

    @patch("tts.load_api_key", return_value="private-key")
    @patch("tts.requests.post")
    def test_invalid_or_excessive_audio_is_never_played(self, post, _auth):
        for data in (b"", b"{error: secret}", wav()[:-2], wav()+b"extra", wav(16000), wav(channels=2)):
            mock_audio(post, data)
            with self.assertRaises(VoiceError):
                ElevenLabsVoice().synthesize("Olá.", threading.Event())
        http = mock_audio(post)
        http.iter_content.return_value = [wav(), wav()]
        with patch("tts.MAX_AUDIO_BYTES", len(wav())+2), self.assertRaises(VoiceError):
            ElevenLabsVoice().synthesize("Olá.", threading.Event())

    @patch("tts.load_api_key")
    @patch("tts.requests.post")
    def test_invalid_profile_is_rejected_before_auth_or_billing(self, post, auth):
        original = json.loads(Path("config/tts.json").read_text())
        invalid = [None, [], {}, {**original, "provider": "gemini-developer-api"},
                   {**original, "model": "unknown"}, {**original, "voice_id": "../voice"},
                   {**original, "language_code": "pt-BR"}, {**original, "stability": True},
                   {**original, "stability": 2}, {**original, "base_direction": "[unsafe]"}]
        for config in invalid:
            with patch("tts.Path.read_text", return_value=json.dumps(config)), self.assertRaises(VoiceError):
                ElevenLabsVoice().synthesize("Olá.", threading.Event())
        auth.assert_not_called()
        post.assert_not_called()

    @patch.dict(os.environ, {}, clear=True)
    def test_key_file_and_environment_precedence_without_network_or_google_auth(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"key"
            config = {"api_key_file": str(path)}
            with self.assertRaisesRegex(VoiceError, "setup-elevenlabs"):
                load_api_key(config)
            path.write_text("file-private-key\n")
            self.assertEqual(load_api_key(config), "file-private-key")
            with patch.dict(os.environ, {"ELEVENLABS_API_KEY": "env-private-key"}):
                self.assertEqual(load_api_key(config), "env-private-key")
            with patch.dict(os.environ, {"ELEVENLABS_API_KEY": ""}), self.assertRaises(VoiceError):
                load_api_key(config)
            for key in ("", "short", "key with spaces", "x"*4097, "não-ascii"):
                with self.assertRaises(VoiceError) as error:
                    validate_api_key(key)
                self.assertNotIn("file-private-key", str(error.exception))

    def test_native_player_receives_original_24khz_wav_without_linux_fallback(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"voice.wav"
            path.write_bytes(wav())
            with patch("playback.WindowsPlayback") as native:
                self.assertIs(play_wav(path, "windows"), native.return_value)
                native.assert_called_once_with(path, 1.0)
            with patch("playback.resolve_playback_backend", return_value="windows"), \
                    patch("playback.WindowsPlayback", side_effect=RuntimeError("device unavailable")), \
                    patch("playback.Playback") as linux:
                with self.assertRaisesRegex(RuntimeError, "device unavailable"):
                    play_wav(path)
                linux.assert_not_called()


class FakePlayer:
    def __init__(self):
        self.active = True
        self.stopped = threading.Event()
        self.error = None

    def stop(self):
        self.active = False
        self.stopped.set()

    def completion_error(self):
        return self.error


class VoiceMeterTests(unittest.TestCase):
    def test_envelope_uses_audio_at_played_cursor_and_silence_has_no_motion(self):
        import numpy as np
        envelope = AudioEnvelope(np.concatenate((np.zeros(960), np.full(960, .5),
                                                  np.full(960, .25))), 24000)
        self.assertEqual(envelope.at(0), -90)
        self.assertEqual(envelope.at(.04), -90)
        self.assertAlmostEqual(envelope.at(.08), -6.0206, places=4)
        self.assertAlmostEqual(envelope.at(.12), -12.0412, places=4)
        self.assertEqual(envelope.at(.13), -90)
        self.assertEqual(envelope.at(-1), -90)

    def test_windows_meter_follows_device_progress_and_rejects_bad_positions(self):
        import numpy as np
        player = WindowsPlayback.__new__(WindowsPlayback)
        player.position_seconds = 0
        player.envelope = AudioEnvelope(np.concatenate((np.zeros(960), np.full(960, .5))), 24000)
        player.ready, player.done, player.cancelled = (threading.Event() for _ in range(3))
        player.error = None
        player.stderr = io.BytesIO()
        events = [dict(event="started", message="Test Speaker"),
                  dict(event="progress", position_seconds=.08),
                  dict(event="progress", position_seconds=-1),
                  dict(event="progress", position_seconds="invalid"), dict(event="finished")]
        player.process = Mock(stdout=[json.dumps(event).encode() for event in events])
        player.process.wait.return_value = 0
        player._read_events()
        self.assertEqual(player.position_seconds, .08)
        self.assertAlmostEqual(player.voice_level, -6.0206, places=4)
        with patch("playback.time.monotonic", return_value=player.position_updated_at + .21):
            self.assertEqual(player.voice_level, -90)
        self.assertTrue(player.done.is_set())
        self.assertIsNone(player.error)

    def worker(self):
        events = []
        player = FakePlayer()
        player.voice_level = -12.0
        worker = VoiceWorker(Mock(synthesize=Mock(return_value=wav())),
                             lambda event, **fields: events.append(dict(event=event, **fields)),
                             player_factory=Mock(return_value=player))
        self.addCleanup(worker.close)
        worker.start(1, "Olá")
        self.assertTrue(wait_until(lambda: worker.latest_level is not None))
        worker.poll()
        self.assertEqual(events[-1], dict(event="voice_level", id=1, level_db=-12.0, playing=True))
        return worker, player, events

    def test_legacy_meter_keeps_only_latest_value_and_resets_when_device_drains(self):
        worker, player, events = self.worker()
        player.voice_level = -90.0
        self.assertTrue(wait_until(lambda: worker.latest_level is not None
                                  and worker.latest_level["level_db"] == -90))
        self.assertTrue(worker.results.empty())
        worker.poll()
        self.assertEqual(events[-1], dict(event="voice_level", id=1, level_db=-90.0, playing=True))
        player.active = False
        self.assertTrue(wait_until(lambda: not worker.output_active.is_set()
                                  and not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-2], dict(event="voice_level", id=1, level_db=-90.0, playing=False))
        self.assertEqual(events[-1]["phase"], "done")

    def test_legacy_meter_cancel_clears_pending_samples_and_cannot_restart(self):
        worker, player, events = self.worker()
        self.assertTrue(wait_until(lambda: worker.latest_level is not None))
        worker.cancel(notify=True)
        self.assertTrue(player.stopped.wait(1))
        worker.poll()
        self.assertEqual(events[-2], dict(event="voice_level", id=1, level_db=-90.0, playing=False))
        self.assertEqual(events[-1]["phase"], "cancelled")
        self.assertIsNone(worker.latest_level)

    def test_legacy_meter_error_returns_to_microphone(self):
        worker, player, events = self.worker()
        player.error = "Saída desconectada"
        player.active = False
        self.assertTrue(wait_until(lambda: not worker.output_active.is_set()
                                  and not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-2], dict(event="voice_level", id=1, level_db=-90.0, playing=False))
        self.assertEqual(events[-1]["phase"], "error")


class FlowTests(unittest.TestCase):
    def create(self, api=None, factory=None):
        events = []
        player = FakePlayer()
        api = api or Mock(synthesize=Mock(return_value=wav()))
        factory = factory or Mock(return_value=player)
        worker = VoiceWorker(api, lambda event, **fields: events.append(fields), player_factory=factory)
        self.addCleanup(worker.close)
        return worker, events, player, factory

    def test_completion_waits_for_device_drain_and_cleans_file_and_echo_tail(self):
        worker, events, player, factory = self.create()
        self.assertFalse(worker.start(1, " "))
        self.assertTrue(worker.start(1, "Olá"))
        self.assertFalse(worker.start(1, "Olá"))
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertEqual([event["phase"] for event in events], ["generating", "playing"])
        self.assertTrue(worker.muted)
        path = factory.call_args.args[0]
        self.assertTrue(path.is_file())
        player.active = False
        self.assertTrue(wait_until(lambda: not worker.output_active.is_set()))
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "done")
        self.assertFalse(path.exists())
        self.assertTrue(player.stopped.is_set())
        self.assertTrue(worker.muted)
        with patch("tts.time.monotonic", return_value=worker.muted_until + 1):
            self.assertFalse(worker.muted)
        factory.assert_called_once()

    def test_space_cancel_stops_device_without_late_done_and_close_is_idempotent(self):
        worker, events, player, _ = self.create()
        worker.start(1, "Olá")
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        worker.cancel(notify=True)
        self.assertTrue(player.stopped.wait(timeout=1))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "cancelled")
        self.assertNotIn("done", [event["phase"] for event in events])
        worker.close()
        worker.close()
        self.assertFalse(worker.thread.is_alive())
        self.assertFalse(worker.start(2, "não pode"))

    def test_cancel_during_http_never_starts_old_audio_and_newest_request_wins(self):
        started, release = threading.Event(), threading.Event()
        calls = []
        def synthesize(text, cancelled):
            calls.append(text)
            if text == "antigo":
                started.set()
                release.wait(timeout=2)
            return wav()
        worker, events, player, factory = self.create(Mock(synthesize=synthesize))
        try:
            worker.start(1, "antigo")
            self.assertTrue(started.wait(timeout=1))
            self.assertFalse(worker.muted)
            worker.start(2, "substituído")
            worker.start(3, "novo")
            release.set()
            self.assertTrue(wait_until(lambda: not worker.results.empty()))
            worker.poll()
            self.assertEqual(events[-1], {"id": 3, "phase": "playing"})
            self.assertEqual(calls, ["antigo", "novo"])
            factory.assert_called_once()
        finally:
            release.set()
            worker.close()
        self.assertTrue(player.stopped.is_set())

    def test_closing_during_http_prevents_audio_even_after_response_arrives(self):
        started, release = threading.Event(), threading.Event()
        def synthesize(*args):
            started.set()
            release.wait(timeout=2)
            return wav()
        worker, events, _, factory = self.create(Mock(synthesize=synthesize))
        try:
            worker.start(1, "oi")
            self.assertTrue(started.wait(timeout=1))
            worker.close()
            release.set()
            worker.thread.join(timeout=1)
            worker.poll()
            factory.assert_not_called()
            self.assertEqual([event["phase"] for event in events], ["generating"])
        finally:
            release.set()

    def test_native_start_failure_does_not_crash_worker_or_block_next_voice(self):
        player = FakePlayer()
        factory = Mock(side_effect=[RuntimeError("private detail"), player])
        worker, events, _, _ = self.create(factory=factory)
        worker.start(1, "primeiro")
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "error")
        self.assertNotIn("private detail", events[-1]["message"])
        worker.start(2, "segundo")
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "playing")

    def test_muted_device_explains_missing_sound_and_releases_echo_guard(self):
        factory = Mock(side_effect=PlaybackError("Saída do Windows está muda: Test Speaker"))
        worker, events, _, _ = self.create(factory=factory)
        worker.start(1, "Olá")
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "error")
        self.assertIn("muda: Test Speaker", events[-1]["message"])
        self.assertTrue(events[-1]["message"].startswith("Voz gerada."))
        self.assertFalse(worker.output_active.is_set())


if __name__ == "__main__":
    unittest.main()
