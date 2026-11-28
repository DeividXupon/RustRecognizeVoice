"""Confirmações de fontes têm cache e histórico independentes das esperas."""

import hashlib
import json
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch

from test_tts import wav
from xupon.adapters.tts.elevenlabs.voice import load_voice_config
from xupon.adapters.tts.elevenlabs.voice import waiting_bank as load_bank
from xupon.voice_interaction.speech_output.waiting_audio import WaitingAudioBank, cached_research_loop, fingerprint, load_settings


class ResearchFoundBankTests(unittest.TestCase):
    def test_found_selection_never_repeats_or_changes_other_histories(self):
        waiting = [dict(id="waiting-a"), dict(id="waiting-b")]
        research = [dict(id="research-a", purpose="research"),
                    dict(id="research-b", purpose="research")]
        found = [dict(id=f"found-{index}", purpose="research_found") for index in range(8)]
        loop = dict(id="typing-humming", purpose="research_loop")
        bank = WaitingAudioBank(waiting + research + found, .5, random.Random(42), loop)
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

    def test_only_played_found_clip_is_remembered_and_old_banks_still_work(self):
        found = [dict(id="found-a", purpose="research_found"),
                 dict(id="found-b", purpose="research_found")]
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

    def test_settings_accept_found_group_and_reject_colliding_ids(self):
        preset = dict(id="found-a", label="Achei", script="[pleased] Achei.", purpose="research_found")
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
    def test_cached_found_clip_loads_offline_and_checks_voice_script_and_audio(self, post):
        voice = load_voice_config()
        preset = dict(id="found", label="Achei", script="[pleased] Achei.", purpose="research_found")
        audio = wav()
        entry = dict(fingerprint=fingerprint(voice, preset["script"]),
                     sha256=hashlib.sha256(audio).hexdigest())
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            path = directory / "found.wav"
            path.write_bytes(audio)
            manifest_path = directory / "manifest.json"
            manifest_path.write_text(json.dumps({"found": entry}))
            config = dict(enabled=True, delay_ms=1000, directory=folder, presets=[preset])
            with patch("xupon.voice_interaction.speech_output.waiting_audio.load_settings", return_value=config):
                bank = load_bank()
                self.assertEqual(bank.research_found_clip(), {**preset, "path": path})
                self.assertIsNone(bank.choose())
                self.assertIsNone(bank.research_clip())
                with patch("xupon.adapters.tts.elevenlabs.voice.load_voice_config", return_value={**voice, "voice_id": "changed"}):
                    self.assertIsNone(load_bank())
                preset["script"] = "Encontrei."
                self.assertIsNone(load_bank())
                preset["script"] = "[pleased] Achei."
                path.write_bytes(audio[:-2])
                self.assertIsNone(load_bank())
                path.unlink()
                self.assertIsNone(load_bank())
        post.assert_not_called()

    def test_humming_loop_matches_active_voice_without_disabling_other_clips(self):
        voice = load_voice_config()
        changed_voice = {**voice, "voice_id": "changed"}
        preset = dict(id="found", label="Achei", script="[pleased] Achei.", purpose="research_found")
        audio = wav()
        digest = hashlib.sha256(audio).hexdigest()
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / "found.wav").write_bytes(audio)
            (directory / "typing-humming.wav").write_bytes(audio)
            loop = dict(enabled=True, id="typing-humming", label="Digitando e cantarolando",
                        file="typing-humming.wav", gain=.65)
            entry = dict(sha256=digest, voice_fingerprint=fingerprint(voice, "research-humming-v1"))
            manifest = {
                "found": dict(sha256=digest, fingerprint=fingerprint(voice, preset["script"])),
                "typing-humming": entry,
            }
            config = dict(enabled=True, delay_ms=1000, directory=folder,
                          presets=[preset], research_loop=loop)
            manifest_path = directory / "manifest.json"
            manifest_path.write_text(json.dumps(manifest))
            with patch("xupon.voice_interaction.speech_output.waiting_audio.load_settings", return_value=config):
                self.assertIsNotNone(load_bank().research_loop())
                # O preset falado foi atualizado para a voz nova; a mistura antiga não foi.
                manifest["found"]["fingerprint"] = fingerprint(changed_voice, preset["script"])
                manifest_path.write_text(json.dumps(manifest))
                with patch("xupon.adapters.tts.elevenlabs.voice.load_voice_config", return_value=changed_voice):
                    bank = load_bank()
                    self.assertEqual(bank.research_found_clip()["id"], "found")
                    self.assertIsNone(bank.research_loop())
            self.assertIsNone(cached_research_loop(folder, loop, manifest))
            self.assertIsNone(cached_research_loop(folder, loop, manifest, changed_voice))
            self.assertIsNotNone(cached_research_loop(folder, loop, manifest, voice))
            # Digitação sem voz continua válida sem um perfil de TTS.
            del entry["voice_fingerprint"]
            self.assertIsNotNone(cached_research_loop(folder, loop, manifest))
            self.assertIsNotNone(cached_research_loop(folder, loop, manifest, changed_voice))


if __name__ == "__main__":
    unittest.main()
