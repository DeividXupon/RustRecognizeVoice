"""Behavior tests for research audio bank."""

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


class ResearchBankTests(unittest.TestCase):
    def test_research_choices_vary_without_repeating_or_changing_ordinary_history(
        self,
    ) -> None:
        """Given a bank of local research audio,
        When research cues are selected repeatedly,
        Then they vary independently of ordinary waiting history.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_audio_bank.py#L16-L33
        """
        ordinary = [dict(id="waiting-one"), dict(id="waiting-two")]
        research = [
            dict(id=f"research-{index}", purpose="research") for index in range(8)
        ]
        loop = dict(id="typing", purpose="research_loop")
        bank = WaitingAudioBank(ordinary + research, 0.5, random.Random(42), loop)
        bank.played(ordinary[0])
        seen = set()
        for _ in range(100):
            clip = bank.research_clip()
            self.assertNotEqual(clip["id"], bank.last_research_id)
            seen.add(clip["id"])
            bank.played(clip)
            bank.played(loop)
            self.assertEqual(bank.last_id, "waiting-one")
            self.assertEqual(bank.choose()["id"], "waiting-two")
            self.assertIs(bank.research_loop(), loop)
        self.assertEqual(seen, {clip["id"] for clip in research})
        self.assertEqual(bank.clips, ordinary)

    def test_selection_only_remembers_research_that_actually_played(self) -> None:
        """Given a bank of local research audio,
        When a selected research cue never plays,
        Then it does not count as recent playback.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_audio_bank.py#L35-L48
        """
        research = [dict(id="a", purpose="research"), dict(id="b", purpose="research")]
        bank = WaitingAudioBank(research, rng=random.Random(12))
        for _ in range(5):
            bank.research_clip()
        self.assertIsNone(bank.last_research_id)
        bank.played(research[0])
        self.assertEqual(bank.research_clip()["id"], "b")
        self.assertEqual(bank.research_clip()["id"], "b")
        single = WaitingAudioBank(research[:1])
        single.played(single.research_clip())
        self.assertEqual(single.research_clip()["id"], "a")
        self.assertIsNone(WaitingAudioBank([]).research_clip())
        self.assertIsNone(single.research_loop())

    def test_loop_configuration_rejects_unsafe_paths_invalid_gain_and_collisions(
        self,
    ) -> None:
        """Given a bank of local research audio,
        When loop configuration contains unsafe paths, gain or collisions,
        Then it is rejected.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_audio_bank.py#L50-L71
        """
        config = dict(
            enabled=True,
            delay_ms=1000,
            directory="data",
            presets=[
                dict(
                    id="voice",
                    label="Pesquisa",
                    script="Vou pesquisar.",
                    purpose="research",
                )
            ],
        )
        loop = dict(
            enabled=True,
            id="typing",
            label="Pesquisando · digitando",
            file="typing.wav",
            gain=0.22,
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text(json.dumps(config))
            self.assertNotIn("research_loop", load_settings(path))
            path.write_text(json.dumps(dict(config, research_loop=loop)))
            self.assertEqual(load_settings(path)["research_loop"], loop)
            for field, values in {
                "gain": (0, -1, 1.1, True, "0.2", float("nan"), float("inf")),
                "file": (
                    "../typing.wav",
                    "/tmp/typing.wav",
                    "..\\typing.wav",
                    "typing.mp3",
                ),
                "id": ("voice", "invalid/id", ""),
                "enabled": (1, "true"),
            }.items():
                for value in values:
                    with self.subTest(field=field, value=value):
                        path.write_text(
                            json.dumps(
                                dict(config, research_loop={**loop, field: value})
                            )
                        )
                        with self.assertRaises(ValueError):
                            load_settings(path)

    @patch("xupon.adapters.tts.elevenlabs.voice.requests.post")
    def test_loop_loads_offline_with_hash_and_pcm_validation_without_voice_fingerprint(
        self, post: Mock
    ) -> None:
        """Given a bank of local research audio,
        When an offline loop is loaded,
        Then its hash and PCM are validated independently of the voice fingerprint.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_audio_bank.py#L74-L101
        """
        voice = load_voice_config()
        preset = dict(
            id="speech",
            label="Vou pesquisar",
            script="Vou pesquisar.",
            purpose="research",
        )
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            audio = wav()
            digest = hashlib.sha256(audio).hexdigest()
            (directory / "speech.wav").write_bytes(audio)
            (directory / "typing.wav").write_bytes(audio)
            loop = dict(
                enabled=True,
                id="typing",
                label="Pesquisando · digitando",
                file="typing.wav",
                gain=0.22,
            )
            manifest = {
                "speech": dict(
                    fingerprint=fingerprint(voice, preset["script"]), sha256=digest
                ),
                "typing": dict(sha256=digest, source="local fixture"),
            }
            (directory / "manifest.json").write_text(json.dumps(manifest))
            config = dict(
                enabled=True,
                delay_ms=1000,
                directory=folder,
                presets=[preset],
                research_loop=loop,
            )
            with patch(
                "xupon.voice_interaction.speech_output.waiting_audio.load_settings",
                return_value=config,
            ):
                bank = load_bank()
                self.assertEqual(bank.research_clip()["id"], "speech")
                cached = bank.research_loop()
                self.assertEqual(
                    cached,
                    dict(
                        id="typing",
                        label=loop["label"],
                        path=directory / "typing.wav",
                        gain=0.22,
                        purpose="research_loop",
                    ),
                )
                # Cache verification happens when loading; no file/network IO in selection.
                (directory / "typing.wav").unlink()
                self.assertIs(bank.research_loop(), cached)
                self.assertIsNone(load_bank().research_loop())
                loop["enabled"] = False
                (directory / "typing.wav").write_bytes(audio)
                self.assertIsNone(load_bank().research_loop())
            post.assert_not_called()

    def test_bad_or_missing_effect_keeps_research_speech_available(self) -> None:
        """Given a bank of local research audio,
        When a loop effect is bad or missing,
        Then research speech remains available.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_audio_bank.py#L103-L126
        """
        voice = load_voice_config()
        preset = dict(
            id="speech", label="Pesquisa", script="Vou pesquisar.", purpose="research"
        )
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            audio = wav()
            (directory / "speech.wav").write_bytes(audio)
            loop = dict(
                enabled=True,
                id="typing",
                label="Digitando",
                file="typing.wav",
                gain=0.22,
            )
            manifest = {
                "speech": dict(
                    fingerprint=fingerprint(voice, preset["script"]),
                    sha256=hashlib.sha256(audio).hexdigest(),
                )
            }
            config = dict(
                enabled=True,
                delay_ms=1000,
                directory=folder,
                presets=[preset],
                research_loop=loop,
            )
            with patch(
                "xupon.voice_interaction.speech_output.waiting_audio.load_settings",
                return_value=config,
            ):
                for data, expected_hash in (
                    (b"broken wav", None),
                    (wav(rate=16000), None),
                    (audio, "wrong hash"),
                    (b"", None),
                ):
                    with self.subTest(size=len(data), expected_hash=expected_hash):
                        (directory / "typing.wav").write_bytes(data)
                        manifest["typing"] = {
                            "sha256": expected_hash or hashlib.sha256(data).hexdigest()
                        }
                        (directory / "manifest.json").write_text(json.dumps(manifest))
                        bank = load_bank()
                        self.assertEqual(bank.research_clip()["id"], "speech")
                        self.assertIsNone(bank.research_loop())
                (directory / "typing.wav").unlink()
                self.assertIsNone(load_bank().research_loop())
                self.assertIsNone(cached_research_loop(folder, loop, {}))

    def test_loop_symlink_cannot_escape_asset_directory(self) -> None:
        """Given a bank of local research audio,
        When a loop path follows a symlink outside the bank,
        Then the asset is refused.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_research_audio_bank.py#L128-L138
        """
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            directory = root / "assets"
            directory.mkdir()
            audio = wav()
            (root / "outside.wav").write_bytes(audio)
            (directory / "typing.wav").symlink_to(root / "outside.wav")
            loop = dict(
                enabled=True,
                id="typing",
                label="Digitando",
                file="typing.wav",
                gain=0.22,
            )
            manifest = {"typing": dict(sha256=hashlib.sha256(audio).hexdigest())}
            self.assertIsNone(cached_research_loop(directory, loop, manifest))
