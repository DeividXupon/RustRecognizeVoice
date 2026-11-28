import hashlib
import json
from pathlib import Path
import random
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from test_tts import FakePlayer, mock_audio, wait_until, wav
from xupon.adapters.tts.elevenlabs.voice import ElevenLabsVoice, load_voice_config
from xupon.voice_interaction.speech_output.ports import VoiceError
from xupon.voice_interaction.speech_output.legacy import VoiceWorker
from xupon.adapters.tts.elevenlabs.voice import waiting_bank as load_bank
from xupon.voice_interaction.speech_output.waiting_audio import WaitingAudioBank, cached_clip, fingerprint, load_settings


class BankTests(unittest.TestCase):
    def test_farewell_groups_do_not_mix_and_keep_separate_repeat_history(self):
        clips = [dict(id=f"{kind}-{i}", purpose="farewell", outcome=kind)
                 for kind in ("answered", "incomplete") for i in range(3)]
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
        partial = WaitingAudioBank([clip for clip in clips if clip["outcome"] == "answered"])
        self.assertIsNone(partial.farewell_clip("incomplete"))

    def test_farewells_are_weighted_separate_and_do_not_repeat_immediately(self):
        clips = [dict(id="discreta", purpose="farewell", weight=5),
                 dict(id="rara", purpose="farewell", weight=1),
                 dict(id="outra", purpose="farewell", weight=5)]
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

    def test_research_clip_is_separate_and_never_changes_the_random_waiting_history(self):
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

    def test_settings_allow_multiple_research_clips_but_reject_duplicate_ids_or_unknown_purpose(self):
        preset = dict(id="research", label="Pesquisa", script="Pesquisando.", purpose="research")
        settings = dict(enabled=True, delay_ms=1000, directory="data", presets=[preset])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"settings.json"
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

    def test_random_selection_never_repeats_previous_and_can_reach_all_clips(self):
        bank = WaitingAudioBank([dict(id=str(i)) for i in range(20)], rng=random.Random(42))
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
    def test_bank_is_offline_and_rejects_missing_corrupt_or_changed_voice_and_script(self, post):
        voice = load_voice_config()
        preset = dict(id="test", label="Olá", script="[curious] Olá.")
        audio = wav()
        entry = dict(fingerprint=fingerprint(voice, preset["script"]),
                     sha256=hashlib.sha256(audio).hexdigest())
        with tempfile.TemporaryDirectory() as folder:
            self.assertIsNone(cached_clip(folder, preset, entry, voice))
            path = Path(folder)/"test.wav"
            path.write_bytes(audio)
            self.assertEqual(cached_clip(folder, preset, entry, voice)["path"], path)
            self.assertIsNone(cached_clip(folder, preset, entry, {**voice, "voice_id": "another"}))
            self.assertIsNone(cached_clip(folder, {**preset, "script": "Outro."}, entry, voice))
            path.write_bytes(audio[:-2])
            self.assertIsNone(cached_clip(folder, preset, entry, voice))
            manifest = Path(folder)/"manifest.json"
            manifest.write_text(json.dumps({"test": entry}))
            settings = dict(enabled=True, delay_ms=1000, directory=folder, presets=[preset])
            with patch("xupon.voice_interaction.speech_output.waiting_audio.load_settings", return_value=settings):
                self.assertIsNone(load_bank())
                path.write_bytes(audio)
                self.assertEqual(len(load_bank().clips), 1)
                preset["purpose"] = "research"
                self.assertEqual(load_bank().clips, [])
                self.assertEqual(load_bank().research_clip()["id"], "test")
                settings["enabled"] = False
                self.assertIsNone(load_bank())
        post.assert_not_called()

    @patch("xupon.adapters.tts.elevenlabs.voice.load_api_key", return_value="private-key")
    @patch("xupon.adapters.tts.elevenlabs.voice.requests.post")
    def test_generation_keeps_native_tags_and_short_vocalizations(self, post, _auth):
        mock_audio(post)
        ElevenLabsVoice().synthesize_preset("[mischievous] [chuckles] Heh.", threading.Event())
        self.assertIn("[chuckles] Heh.", post.call_args.kwargs["json"]["text"])
        with self.assertRaises(VoiceError):
            ElevenLabsVoice().synthesize("[risada]", threading.Event())
        post.assert_called_once()


class WaitingFlowTests(unittest.TestCase):
    def create(self, delay=0, api=None, factory=None, research=False):
        events = []
        player = FakePlayer()
        factory = factory or Mock(return_value=player)
        clips = [dict(id="hmm", label="Hmm…", path=Path("preset.wav"))]
        if research:
            clips.append(dict(id="research", purpose="research", path=Path("research.wav"),
                              label="Vou ampliar meus conhecimentos sobre isso na internet."))
        bank = WaitingAudioBank(clips, delay)
        worker = VoiceWorker(api or Mock(synthesize=Mock(return_value=wav())),
                             lambda event, **fields: events.append(fields),
                             player_factory=factory, waiting_bank=bank)
        self.addCleanup(worker.close)
        return worker, events, player, factory

    def test_research_notice_is_once_after_initial_filler_and_does_not_overlap_final(self):
        initial, research, final = FakePlayer(), FakePlayer(), FakePlayer()
        factory = Mock(side_effect=[initial, research, final])
        worker, events, _, _ = self.create(factory=factory, research=True)
        worker.begin(1)
        self.assertTrue(wait_until(lambda: factory.call_count == 1))
        self.assertTrue(worker.note_research(1, "searching"))
        self.assertTrue(worker.note_research(1, "done"))
        self.assertFalse(worker.note_research(9, "done"))
        self.assertFalse(worker.note_research(1, "invalid"))
        self.assertEqual(factory.call_count, 1)
        initial.active = False
        self.assertTrue(wait_until(lambda: factory.call_count == 2))
        self.assertTrue(initial.stopped.is_set())
        self.assertEqual(factory.call_args.args[0].name, "research.wav")
        self.assertEqual(worker.waiting_bank.last_id, "hmm")
        worker.start(1, "Resposta pesquisada.")
        self.assertTrue(wait_until(worker.request.ready.is_set))
        self.assertEqual(factory.call_count, 2)
        research.active = False
        self.assertTrue(wait_until(lambda: factory.call_count == 3))
        self.assertTrue(research.stopped.is_set())
        final.active = False
        self.assertTrue(wait_until(lambda: not worker.output_active.is_set()))
        worker.poll()
        self.assertEqual(sum(e.get("message", "").startswith("Vou ampliar") for e in events), 1)
        self.assertEqual([e["phase"] for e in events],
                         ["generating", "waiting", "generating", "waiting", "generating", "playing", "done"])

    def test_research_ready_text_skips_second_notice_even_if_tts_is_still_busy(self):
        release = threading.Event()
        initial, final = FakePlayer(), FakePlayer()
        factory = Mock(side_effect=[initial, final])
        def synthesize(*_):
            release.wait(2)
            return wav()
        worker, events, _, _ = self.create(api=Mock(synthesize=synthesize), factory=factory, research=True)
        self.addCleanup(release.set)
        worker.begin(1)
        worker.note_research(1, "searching")
        self.assertTrue(wait_until(lambda: factory.call_count == 1))
        worker.start(1, "Resposta pronta.")
        initial.active = False
        self.assertTrue(initial.stopped.wait(1))
        self.assertEqual(factory.call_count, 1)
        release.set()
        self.assertTrue(wait_until(lambda: factory.call_count == 2))
        self.assertNotEqual(factory.call_args.args[0].name, "research.wav")
        final.active = False
        self.assertTrue(wait_until(lambda: not worker.output_active.is_set()))
        worker.poll()
        self.assertFalse(any(e.get("message", "").startswith("Vou ampliar") for e in events))

    def test_research_wait_after_initial_clip_is_cancelled_and_never_leaks_to_next_turn(self):
        initial, newer = FakePlayer(), FakePlayer()
        factory = Mock(side_effect=[initial, newer])
        worker, _, _, _ = self.create(factory=factory, research=True)
        worker.begin(1)
        self.assertTrue(wait_until(lambda: factory.call_count == 1))
        initial.active = False
        self.assertTrue(initial.stopped.wait(1))
        old = worker.request
        worker.begin(2)
        self.assertTrue(wait_until(lambda: factory.call_count == 2))
        self.assertTrue(old.cancelled.is_set())
        self.assertFalse(worker.note_research(1, "searching"))
        self.assertEqual(factory.call_args.args[0].name, "preset.wav")
        worker.cancel(notify=True)
        self.assertTrue(newer.stopped.wait(1))
        self.assertFalse(worker.note_research(2, "searching"))
        self.assertEqual(factory.call_count, 2)

    def test_one_filler_covers_llm_and_tts_wait_without_overlap_and_keeps_echo_guard(self):
        release = threading.Event()
        synthesized = threading.Event()
        filler, final = FakePlayer(), FakePlayer()
        def synthesize(*_):
            release.wait(2)
            synthesized.set()
            return wav()
        def play(path, _backend):
            self.assertTrue(worker.muted)
            if path.name == "preset.wav":
                return filler
            self.assertTrue(filler.stopped.is_set())
            return final
        factory = Mock(side_effect=play)
        worker, events, _, _ = self.create(api=Mock(synthesize=synthesize), factory=factory)
        try:
            worker.begin(1)
            self.assertTrue(wait_until(lambda: not worker.results.empty()))
            worker.poll()
            self.assertEqual(events[-1]["phase"], "waiting")
            self.assertTrue(worker.muted)
            worker.start(1, "Resposta.")
            release.set()
            self.assertTrue(synthesized.wait(1))
            self.assertEqual(factory.call_count, 1)
            filler.active = False
            self.assertTrue(wait_until(lambda: factory.call_count == 2))
            self.assertTrue(wait_until(lambda: not worker.results.empty()))
            worker.poll()
            self.assertEqual(events[-1]["phase"], "playing")
            final.active = False
            self.assertTrue(wait_until(lambda: not worker.output_active.is_set()))
            self.assertTrue(wait_until(lambda: not worker.results.empty()))
            worker.poll()
            self.assertEqual([e["phase"] for e in events],
                             ["generating", "waiting", "generating", "playing", "done"])
            self.assertTrue(worker.muted)
            self.assertEqual(factory.call_count, 2)
        finally:
            release.set()

    def test_fast_final_audio_skips_delayed_filler_entirely(self):
        worker, events, player, factory = self.create(delay=10)
        worker.begin(1)
        worker.start(1, "Resposta rápida.")
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "playing")
        player.active = False
        self.assertTrue(wait_until(lambda: not worker.output_active.is_set()))
        worker.poll()
        self.assertNotIn("waiting", [e["phase"] for e in events])
        factory.assert_called_once()
        self.assertIsNone(worker.waiting_bank.last_id)

    def test_space_during_waiting_stops_preset_and_suppresses_later_tts_for_same_id(self):
        worker, events, player, factory = self.create()
        worker.begin(1)
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        worker.cancel(notify=True)
        self.assertTrue(player.stopped.wait(1))
        self.assertFalse(worker.start(1, "Resposta atrasada."))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "cancelled")
        worker.api.synthesize.assert_not_called()
        factory.assert_called_once()

    def test_cancel_before_timer_and_shutdown_do_not_play_or_synthesize(self):
        worker, events, _, factory = self.create(delay=10)
        worker.begin(1)
        worker.cancel(notify=True)
        worker.begin(2)
        worker.close()
        self.assertFalse(worker.waiting_thread.is_alive())
        self.assertFalse(worker.thread.is_alive())
        self.assertFalse(worker.start(2, "atrasada"))
        factory.assert_not_called()
        worker.api.synthesize.assert_not_called()

    def test_new_request_wakes_old_timer_without_waiting_its_remaining_delay(self):
        worker, events, player, factory = self.create(delay=10)
        worker.begin(1)
        worker.waiting_bank.delay_s = 0
        worker.begin(2)
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-1]["id"], 2)
        self.assertEqual(events[-1]["phase"], "waiting")
        factory.assert_called_once()

    def test_filler_failure_does_not_prevent_final_answer_audio(self):
        player = FakePlayer()
        factory = Mock(side_effect=[RuntimeError("private detail"), player])
        worker, events, _, _ = self.create(factory=factory)
        worker.begin(1)
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertNotIn("private detail", str(events))
        worker.start(1, "Resposta.")
        self.assertTrue(wait_until(lambda: factory.call_count == 2))
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "playing")

    def test_synthesis_error_stops_active_filler_and_does_not_stick_muted(self):
        worker, events, player, _ = self.create(api=Mock(synthesize=Mock(side_effect=VoiceError("quota"))))
        worker.begin(1)
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        worker.start(1, "Resposta.")
        self.assertTrue(wait_until(lambda: not worker.results.empty()))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "error")
        self.assertTrue(player.stopped.wait(1))
        self.assertTrue(wait_until(lambda: not worker.output_active.is_set()))
        worker.poll()
        self.assertEqual(events[-1]["phase"], "error")


if __name__ == "__main__":
    unittest.main()
