"""Check the separate cache and playback history for source-found cues."""

import hashlib
import json
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import Mock, patch
from tests.support.playback import wav
from xupon.adapters.tts.elevenlabs.voice import load_voice_config
from xupon.adapters.tts.elevenlabs.voice import waiting_bank as load_bank
from xupon.voice_interaction.speech_output.waiting_audio import (
    WaitingAudioBank,
    cached_research_loop,
    fingerprint,
    load_settings,
)


class ResearchFoundBankTests(unittest.TestCase):
    def test_found_selection_never_repeats_or_changes_other_histories(self) -> None:
        """Given a research acknowledgement bank,
        When an acknowledgement is selected repeatedly,
        Then it avoids immediate repeats without changing other groups' history.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found_bank.py#L18-L40
        """
        waiting = [dict(id="waiting-a"), dict(id="waiting-b")]
        research = [
            dict(id="research-a", purpose="research"),
            dict(id="research-b", purpose="research"),
        ]
        found = [
            dict(id=f"found-{index}", purpose="research_found") for index in range(8)
        ]
        loop = dict(id="typing-humming", purpose="research_loop")
        bank = WaitingAudioBank(
            waiting + research + found, 0.5, random.Random(42), loop
        )
        bank.played(waiting[0])
        bank.played(research[0])
        seen = set()
        for _ in range(100):
            clip = bank.research_found_clip()
            self.assertNotEqual(clip["id"], bank.last_research_found_id)
            seen.add(clip["id"])
            bank.played(clip)
            bank.played(loop)
            self.assertEqual(bank.choose()["id"], "waiting-b")
            self.assertEqual(bank.research_clip()["id"], "research-b")
            self.assertEqual(bank.last_id, "waiting-a")
            self.assertEqual(bank.last_research_id, "research-a")
            self.assertIs(bank.research_loop(), loop)
        self.assertEqual(seen, {clip["id"] for clip in found})
        self.assertEqual(bank.clips, waiting)

    def test_only_played_found_clip_is_remembered_and_old_banks_still_work(
        self,
    ) -> None:
        """Given a research acknowledgement bank,
        When a selected clip is skipped or an older bank is loaded,
        Then only played clips enter history and older banks remain usable.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found_bank.py#L42-L58
        """
        found = [
            dict(id="found-a", purpose="research_found"),
            dict(id="found-b", purpose="research_found"),
        ]
        bank = WaitingAudioBank(found, rng=random.Random(7))
        for _ in range(10):
            bank.research_found_clip()
        self.assertIsNone(bank.last_research_found_id)
        bank.played(found[0])
        self.assertEqual(bank.research_found_clip(), found[1])
        self.assertEqual(bank.research_found_clip(), found[1])
        single = WaitingAudioBank(found[:1])
        single.played(single.research_found_clip())
        self.assertEqual(single.research_found_clip(), found[0])
        self.assertIsNone(WaitingAudioBank([]).research_found_clip())
        self.assertIsNone(WaitingAudioBank([dict(id="old")]).research_found_clip())
        self.assertIsNone(bank.choose())
        self.assertIsNone(bank.research_clip())

    def test_settings_accept_found_group_and_reject_colliding_ids(self) -> None:
        """Given a research acknowledgement bank,
        When settings define a found group with colliding identifiers,
        Then valid groups are accepted and duplicate IDs rejected.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found_bank.py#L60-L73
        """
        preset = dict(
            id="found-a",
            label="Achei",
            script="[pleased] Achei.",
            purpose="research_found",
        )
        config = dict(enabled=True, delay_ms=1000, directory="data", presets=[preset])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            path.write_text(json.dumps(config))
            self.assertEqual(load_settings(path)["presets"], [preset])
            config["presets"].append({**preset, "id": "found-b"})
            path.write_text(json.dumps(config))
            self.assertEqual(len(load_settings(path)["presets"]), 2)
            config["presets"].append({**preset, "purpose": "research"})
            path.write_text(json.dumps(config))
            with self.assertRaises(ValueError):
                load_settings(path)

    @patch("xupon.adapters.tts.elevenlabs.voice.requests.post")
    def test_cached_found_clip_loads_offline_and_checks_voice_script_and_audio(
        self, post: Mock
    ) -> None:
        """Given a research acknowledgement bank,
        When a cached acknowledgement is loaded offline,
        Then voice, script and audio must match.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found_bank.py#L76-L103
        """
        voice = load_voice_config()
        preset = dict(
            id="found",
            label="Achei",
            script="[pleased] Achei.",
            purpose="research_found",
        )
        audio = wav()
        entry = dict(
            fingerprint=fingerprint(voice, preset["script"]),
            sha256=hashlib.sha256(audio).hexdigest(),
        )
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            path = directory / "found.wav"
            path.write_bytes(audio)
            manifest_path = directory / "manifest.json"
            manifest_path.write_text(json.dumps({"found": entry}))
            config = dict(
                enabled=True, delay_ms=1000, directory=folder, presets=[preset]
            )
            with patch(
                "xupon.voice_interaction.speech_output.waiting_audio.load_settings",
                return_value=config,
            ):
                bank = load_bank()
                self.assertEqual(bank.research_found_clip(), {**preset, "path": path})
                self.assertIsNone(bank.choose())
                self.assertIsNone(bank.research_clip())
                with patch(
                    "xupon.adapters.tts.elevenlabs.voice.load_voice_config",
                    return_value={**voice, "voice_id": "changed"},
                ):
                    self.assertIsNone(load_bank())
                preset["script"] = "Encontrei."
                self.assertIsNone(load_bank())
                preset["script"] = "[pleased] Achei."
                path.write_bytes(audio[:-2])
                self.assertIsNone(load_bank())
                path.unlink()
                self.assertIsNone(load_bank())
        post.assert_not_called()

    def test_humming_loop_matches_active_voice_without_disabling_other_clips(
        self,
    ) -> None:
        """Given a research acknowledgement bank,
        When a humming loop uses another voice,
        Then its mismatch cannot disable unrelated clips.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_found_bank.py#L105-L141
        """
        voice = load_voice_config()
        changed_voice = {**voice, "voice_id": "changed"}
        preset = dict(
            id="found",
            label="Achei",
            script="[pleased] Achei.",
            purpose="research_found",
        )
        audio = wav()
        digest = hashlib.sha256(audio).hexdigest()
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / "found.wav").write_bytes(audio)
            (directory / "typing-humming.wav").write_bytes(audio)
            loop = dict(
                enabled=True,
                id="typing-humming",
                label="Digitando e cantarolando",
                file="typing-humming.wav",
                gain=0.65,
            )
            entry = dict(
                sha256=digest,
                voice_fingerprint=fingerprint(voice, "research-humming-v1"),
            )
            manifest = {
                "found": dict(
                    sha256=digest, fingerprint=fingerprint(voice, preset["script"])
                ),
                "typing-humming": entry,
            }
            config = dict(
                enabled=True,
                delay_ms=1000,
                directory=folder,
                presets=[preset],
                research_loop=loop,
            )
            manifest_path = directory / "manifest.json"
            manifest_path.write_text(json.dumps(manifest))
            with patch(
                "xupon.voice_interaction.speech_output.waiting_audio.load_settings",
                return_value=config,
            ):
                self.assertIsNotNone(load_bank().research_loop())
                # The spoken preset uses the new voice. The cached mix still uses the old one.
                manifest["found"]["fingerprint"] = fingerprint(
                    changed_voice, preset["script"]
                )
                manifest_path.write_text(json.dumps(manifest))
                with patch(
                    "xupon.adapters.tts.elevenlabs.voice.load_voice_config",
                    return_value=changed_voice,
                ):
                    bank = load_bank()
                    self.assertEqual(bank.research_found_clip()["id"], "found")
                    self.assertIsNone(bank.research_loop())
            self.assertIsNone(cached_research_loop(folder, loop, manifest))
            self.assertIsNone(
                cached_research_loop(folder, loop, manifest, changed_voice)
            )
            self.assertIsNotNone(cached_research_loop(folder, loop, manifest, voice))
            # A typing-only effect remains valid without a TTS profile.
            del entry["voice_fingerprint"]
            self.assertIsNotNone(cached_research_loop(folder, loop, manifest))
            self.assertIsNotNone(
                cached_research_loop(folder, loop, manifest, changed_voice)
            )
