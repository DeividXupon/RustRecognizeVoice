"""Behavior tests for waiting audio."""

import hashlib
import json
from pathlib import Path
import random
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from tests.support.playback import mock_audio, wav
from xupon.adapters.tts.elevenlabs.voice import ElevenLabsVoice, load_voice_config
from xupon.voice_interaction.speech_output.ports import VoiceError
from xupon.voice_interaction.speech_output.cue_cache import CueGenerator, render_once
from xupon.adapters.tts.elevenlabs.voice import waiting_bank as load_bank
from xupon.voice_interaction.speech_output.waiting_audio import (
    WaitingAudioBank,
    cached_clip,
    fingerprint,
    load_settings,
)


class BankTests(unittest.TestCase):
    def test_first_selection_generates_a_missing_cue_once(self) -> None:
        """Given an uncached feedback cue and a background synthesizer,
        When the assistant selects the cue before and after its WAV is published,
        Then the first selection continues immediately and later selections reuse one recording.

        Source: docs/engineering/voice-interaction.md#stream-a-spoken-reply
        """
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "cue.wav"
            clip = dict(id="waiting", label="Wait", script="One moment.", path=path)
            published = threading.Event()
            synthesize = Mock(return_value=wav())

            def render_then_notify(destination, text, synth):
                try:
                    return render_once(destination, text, synth)
                finally:
                    published.set()

            with patch(
                "xupon.voice_interaction.speech_output.cue_cache.render_once",
                side_effect=render_then_notify,
            ):
                bank = WaitingAudioBank([clip])
                bank.request_generation = CueGenerator(synthesize).request
                self.assertIsNone(bank.choose())
                self.assertTrue(published.wait(2))
                self.assertEqual(bank.choose(), clip)
                self.assertEqual(bank.choose(), clip)
                synthesize.assert_called_once_with("One moment.")

    def test_farewell_groups_do_not_mix_and_keep_separate_repeat_history(self) -> None:
        """Given a bank of local voice presets,
        When farewells are selected for different outcomes,
        Then groups keep independent choices and repeat history.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_waiting_audio.py#L19-L33
        """
        clips = [
            dict(id=f"{kind}-{i}", purpose="farewell", outcome=kind)
            for kind in ("answered", "incomplete")
            for i in range(3)
        ]
        bank = WaitingAudioBank(clips, rng=random.Random(42))
        previous = {"answered": None, "incomplete": None}
        for _ in range(25):
            for kind in previous:
                clip = bank.farewell_clip(kind)
                self.assertEqual(clip["outcome"], kind)
                self.assertNotEqual(clip["id"], previous[kind])
                previous[kind] = clip["id"]
                bank.played(clip)
        self.assertIsNone(bank.farewell_clip("unknown"))
        partial = WaitingAudioBank(
            [clip for clip in clips if clip["outcome"] == "answered"]
        )
        self.assertIsNone(partial.farewell_clip("incomplete"))

    def test_farewells_are_weighted_separate_and_do_not_repeat_immediately(
        self,
    ) -> None:
        """Given a bank of local voice presets,
        When several weighted farewells are selected,
        Then each stays within its group without immediate repetition.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_waiting_audio.py#L35-L50
        """
        clips = [
            dict(id="discreta", purpose="farewell", weight=5),
            dict(id="rara", purpose="farewell", weight=1),
            dict(id="outra", purpose="farewell", weight=5),
        ]
        bank = WaitingAudioBank(clips + [dict(id="espera")], rng=random.Random(42))
        counts = {clip["id"]: 0 for clip in clips}
        for _ in range(1000):
            clip = bank.farewell_clip()
            self.assertNotEqual(clip["id"], bank.last_farewell_id)
            counts[clip["id"]] += 1
            bank.played(clip)
        self.assertLess(counts["rara"], counts["discreta"])
        self.assertLess(counts["rara"], counts["outra"])
        self.assertIsNone(bank.last_id)
        self.assertEqual(bank.choose()["id"], "espera")
        self.assertIsNone(WaitingAudioBank([]).farewell_clip())

    def test_research_clip_is_separate_and_never_changes_the_random_waiting_history(
        self,
    ) -> None:
        """Given a bank of local voice presets,
        When a research clip is chosen,
        Then the ordinary waiting selection history is unchanged.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_waiting_audio.py#L52-L63
        """
        ordinary = [dict(id="one"), dict(id="two")]
        research = dict(id="research", purpose="research")
        bank = WaitingAudioBank(ordinary + [research], rng=random.Random(42))
        self.assertEqual(bank.research_clip(), research)
        self.assertEqual(bank.clips, ordinary)
        bank.played(ordinary[0])
        bank.played(research)
        self.assertEqual(bank.last_id, "one")
        self.assertEqual(bank.choose(), ordinary[1])
        self.assertIsNone(WaitingAudioBank([research]).choose())
        self.assertIsNone(WaitingAudioBank(ordinary).research_clip())

    def test_settings_allow_multiple_research_clips_but_reject_duplicate_ids_or_unknown_purpose(
        self,
    ) -> None:
        """Given a bank of local voice presets,
        When multiple research clips have duplicate IDs or unknown purposes,
        Then valid variations load and invalid definitions are rejected.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_waiting_audio.py#L65-L82
        """
        preset = dict(
            id="research", label="Pesquisa", script="Pesquisando.", purpose="research"
        )
        settings = dict(enabled=True, delay_ms=1000, directory="data", presets=[preset])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            path.write_text(json.dumps(settings))
            self.assertEqual(load_settings(path)["presets"][0]["purpose"], "research")
            settings["presets"].append({**preset, "id": "duplicate"})
            path.write_text(json.dumps(settings))
            self.assertEqual(len(load_settings(path)["presets"]), 2)
            settings["presets"].append(preset)
            path.write_text(json.dumps(settings))
            with self.assertRaises(ValueError):
                load_settings(path)
            settings["presets"] = [{**preset, "purpose": "unknown"}]
            path.write_text(json.dumps(settings))
            with self.assertRaises(ValueError):
                load_settings(path)

    def test_random_selection_never_repeats_previous_and_can_reach_all_clips(
        self,
    ) -> None:
        """Given a bank of local voice presets,
        When random presets are repeatedly selected,
        Then all can be reached without repeating the immediately previous clip.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_waiting_audio.py#L84-L96
        """
        bank = WaitingAudioBank(
            [dict(id=str(i)) for i in range(20)], rng=random.Random(42)
        )
        seen = set()
        for _ in range(200):
            clip = bank.choose()
            self.assertNotEqual(clip["id"], bank.last_id)
            seen.add(clip["id"])
            bank.played(clip)
        self.assertEqual(len(seen), 20)
        self.assertIsNone(WaitingAudioBank([]).choose())
        bank = WaitingAudioBank([dict(id="only")])
        bank.played(bank.choose())
        self.assertEqual(bank.choose()["id"], "only")

    @patch("xupon.adapters.tts.elevenlabs.voice.requests.post")
    def test_bank_is_offline_and_rejects_missing_corrupt_or_changed_voice_and_script(
        self, post: Mock
    ) -> None:
        """Given a bank of local voice presets,
        When an offline asset is missing, corrupt or has changed voice or script,
        Then the bank rejects the mismatched clip.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_waiting_audio.py#L99-L126
        """
        voice = load_voice_config()
        preset = dict(id="test", label="Olá", script="[curious] Olá.")
        audio = wav()
        entry = dict(
            fingerprint=fingerprint(voice, preset["script"]),
            sha256=hashlib.sha256(audio).hexdigest(),
        )
        with tempfile.TemporaryDirectory() as folder:
            self.assertIsNone(cached_clip(folder, preset, entry, voice))
            path = Path(folder) / "test.wav"
            path.write_bytes(audio)
            self.assertEqual(cached_clip(folder, preset, entry, voice)["path"], path)
            self.assertIsNone(
                cached_clip(folder, preset, entry, {**voice, "voice_id": "another"})
            )
            self.assertIsNone(
                cached_clip(folder, {**preset, "script": "Outro."}, entry, voice)
            )
            path.write_bytes(audio[:-2])
            self.assertIsNone(cached_clip(folder, preset, entry, voice))
            manifest = Path(folder) / "manifest.json"
            manifest.write_text(json.dumps({"test": entry}))
            settings = dict(
                enabled=True, delay_ms=1000, directory=folder, presets=[preset]
            )
            with patch(
                "xupon.voice_interaction.speech_output.waiting_audio.load_settings",
                return_value=settings,
            ):
                self.assertIsNone(load_bank())
                path.write_bytes(audio)
                self.assertEqual(len(load_bank().clips), 1)
                preset["purpose"] = "research"
                self.assertEqual(load_bank().clips, [])
                self.assertEqual(load_bank().research_clip()["id"], "test")
                settings["enabled"] = False
                self.assertIsNone(load_bank())
        post.assert_not_called()

    @patch(
        "xupon.adapters.tts.elevenlabs.voice.load_api_key", return_value="private-key"
    )
    @patch("xupon.adapters.tts.elevenlabs.voice.requests.post")
    def test_generation_keeps_native_tags_and_short_vocalizations(
        self, post: Mock, _auth: Mock
    ) -> None:
        """Given a bank of local voice presets,
        When preset speech is generated,
        Then native tags and short vocalizations are preserved.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_waiting_audio.py#L130-L136
        """
        mock_audio(post)
        ElevenLabsVoice().synthesize_preset(
            "[mischievous] [chuckles] Heh.", threading.Event()
        )
        self.assertIn("[chuckles] Heh.", post.call_args.kwargs["json"]["text"])
        with self.assertRaises(VoiceError):
            ElevenLabsVoice().synthesize("[risada]", threading.Event())
        post.assert_called_once()
