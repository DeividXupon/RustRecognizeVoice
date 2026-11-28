import asyncio
import json
from pathlib import Path
import queue
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import wave

from xupon.voice_interaction.turns.pipeline import Conversation, Metrics, ResponseRuntime, SpeechOnset, Turn
from xupon.conversation.memory import ConversationMemory
from test_transcription import FakeApi, TaggedVad, capture
from xupon.voice_interaction.speech_input.transcription import CommandTranscriber
from xupon.voice_interaction.speech_output.waiting_audio import WaitingAudioBank

PCM = b"\x01\x00" * 2400
SILENT_INPUT = bytes(2560)
VOICE_INPUT = b"\x01\x00" * 1280


def wait_until(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(.005)
    return predicate()


async def gate(event):
    while not event.is_set():
        await asyncio.sleep(.005)


class FakeHost:
    waiting = False
    supports_barge_in = True

    def __init__(self, auto_drain=True):
        self.events = queue.Queue()
        self.lock = threading.Lock()
        self.auto_drain = auto_drain
        self.active = None
        self.begins = []
        self.writes = []
        self.finishes = []
        self.cancels = []
        self.started = set()

    def begin_output(self, turn_id):
        with self.lock:
            if self.active is not None:
                raise AssertionError("Duas saídas abertas ao mesmo tempo")
            self.active = turn_id
            self.begins.append(turn_id)

    def write_output(self, turn_id, pcm):
        with self.lock:
            if self.active != turn_id:
                raise RuntimeError("Áudio de uma saída já cancelada")
            self.writes.append((turn_id, pcm))
            if pcm and turn_id not in self.started:
                self.started.add(turn_id)
                self.events.put(dict(event="started", turn_id=turn_id))

    def finish_output(self, turn_id):
        with self.lock:
            self.finishes.append(turn_id)
        if self.auto_drain:
            self.drain(turn_id)

    def drain(self, turn_id):
        with self.lock:
            if self.active == turn_id:
                self.active = None
            self.events.put(dict(event="drained", turn_id=turn_id))

    def cancel_output(self, turn_id):
        with self.lock:
            self.cancels.append(turn_id)
            if self.active == turn_id:
                self.active = None
            self.events.put(dict(event="cancelled", turn_id=turn_id))

    def poll_output(self):
        try:
            return self.events.get_nowait()
        except queue.Empty:
            return None


class Answers:
    def __init__(self, release=None, error=False):
        self.release = release
        self.error = error
        self.calls = []
        self.cancelled = threading.Event()
        self.finished = threading.Event()
        self.closed = False

    async def stream(self, question, history):
        self.calls.append((question, history))
        try:
            yield "[procla"
            yield "macao] Primeira frase. "
            if self.release is not None and question != "novo":
                await gate(self.release)
            if self.error:
                raise RuntimeError("detalhe privado do provedor")
            yield "[normal] Segunda frase."
        except asyncio.CancelledError:
            self.cancelled.set()
            raise

    async def aclose(self):
        self.closed = True


class Voice:
    def __init__(self, error=False, burst=1):
        self.error, self.burst = error, burst
        self.text = []
        self.produced = 0
        self.cancelled = threading.Event()
        self.finished = threading.Event()
        self.closed = False

    async def stream(self, text):
        try:
            async for part in text:
                self.text.append(part)
                for _ in range(self.burst):
                    self.produced += 1
                    yield PCM
                if self.error:
                    raise RuntimeError("detalhe privado do TTS")
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        finally:
            self.finished.set()

    async def aclose(self):
        self.closed = True


class ResearchAnswers(Answers):
    def __init__(self, release, research_release=None, research_phase="done", error=False):
        super().__init__(release, error)
        self.research_release = research_release
        self.research_phase = research_phase

    async def stream(self, question, history):
        self.calls.append((question, history))
        try:
            if self.research_release:
                await gate(self.research_release)
            yield dict(event="research", phase="searching", query="Consulta pública", message="Pesquisando")
            if self.research_phase != "done":
                yield dict(event="research", phase=self.research_phase, query="Consulta pública")
            await gate(self.release)
            if self.research_phase == "done":
                yield dict(event="research", phase="done", query="Consulta pública",
                           sources=[dict(title="Fonte", url="https://example.com")])
            if self.error:
                raise RuntimeError("detalhe privado")
            yield "Resposta pesquisada."
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.events = []
        loader = patch("xupon.voice_interaction.turns.response.load_error_clip", return_value=None)
        loader.start()
        self.addCleanup(loader.stop)

    def create(self, host=None, answers=None, voice=None, bank=None, queue_chunks=40):
        host = host or FakeHost()
        answers = answers or Answers()
        voice = voice or Voice()
        runtime = ResponseRuntime(host, answers, voice, bank,
                                  lambda event, **fields: self.events.append(dict(event=event, **fields)),
                                  queue_chunks=queue_chunks)
        self.addCleanup(lambda: runtime.close() if runtime.thread.is_alive() else None)
        return runtime, host, answers, voice

    def turn(self, request_id=1, text="pedido"):
        return Turn(request_id, text, [], Metrics(request_id, str(Path(self.folder.name)/"metrics.jsonl")))

    def test_eyes_change_at_playback_progress_after_both_tags_have_been_generated(self):
        host = FakeHost(auto_drain=False)
        runtime, _, _, _ = self.create(host=host)
        runtime.start(self.turn())
        self.assertTrue(wait_until(lambda: bool(host.finishes)))
        self.assertTrue(wait_until(lambda: any(e.get("expression") == "proud" for e in self.events)))
        self.assertFalse(any(e.get("expression") == "neutral" for e in self.events))
        # O provedor de teste já entregou dois trechos de 100 ms e todo o texto.
        output = host.finishes[0]
        host.events.put(dict(event="progress", turn_id=output, played_frames=4200))
        self.assertTrue(wait_until(lambda: any(e.get("expression") == "neutral" for e in self.events)))
        host.drain(output)

    def test_notification_settings_events_are_forwarded_without_interrupting_answer(self):
        class SettingsAnswer:
            async def aclose(self):
                pass
            async def stream(self, question, history):
                yield dict(event='ntfy',phase='searching',message='Preparando',data=None)
                yield dict(event='ntfy',phase='done',message='Pronto',data={'selected':'deivid','people':[]})
                yield 'Configure o aplicativo no celular.'
        runtime,_,_,_=self.create(answers=SettingsAnswer())
        runtime.start(self.turn())
        self.assertTrue(wait_until(lambda:self.has('answer','done')))
        self.assertEqual([e['phase'] for e in self.events if e['event']=='ntfy'],['searching','done'])

    def has(self, event, phase=None, request_id=1):
        return any(e["event"] == event and e.get("id") == request_id
                   and (phase is None or e.get("phase") == phase) for e in self.events)

    def bank(self, delay=0, research=False):
        path = Path(self.folder.name)/"preset.wav"
        with wave.open(str(path), "wb") as writer:
            writer.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            writer.writeframes(PCM)
        clips = [dict(id="hmm", label="Hmm…", path=path)]
        if research:
            clips.append(dict(id="research", purpose="research", path=path,
                              label="Vou ampliar meus conhecimentos sobre isso na internet."))
        return WaitingAudioBank(clips, delay)

    def test_farewell_plays_local_audio_without_an_answer_or_new_followup(self):
        clip = dict(self.bank().clips[0], purpose="farewell")
        bank = WaitingAudioBank([clip])
        runtime, host, answers, voice = self.create(bank=bank)
        runtime.farewell(1, lambda: True)
        self.assertTrue(wait_until(lambda: self.has("voice", "done")))
        self.assertTrue(self.has("farewell_started"))
        self.assertEqual(bank.last_farewell_id, clip["id"])
        self.assertTrue(host.writes)
        self.assertFalse(answers.calls)
        self.assertFalse(voice.text)
        self.assertFalse(self.has("answer"))
        self.assertFalse(self.has("_response_complete"))

    def failing_answers(self):
        class Failing(Answers):
            async def stream(self, question, history):
                raise RuntimeError("private provider detail")
                yield ""
        return Failing()

    def test_error_notice_plays_local_clip_and_keeps_failure_out_of_history(self):
        runtime, host, _, voice = self.create(answers=self.failing_answers())
        runtime.error_clip = self.bank().clips[0]
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual([e["playing"] for e in self.events if e["event"] == "error_notice"], [True, False])
        self.assertTrue(self.has("answer", "error"))
        self.assertEqual(host.writes[0][1], PCM)
        self.assertEqual(turn.text, "")
        self.assertEqual(voice.text, [])
        self.assertEqual(self.events[-1]["outcome"], "answer_error")
        self.assertNotIn("private provider detail", str(self.events))

    def test_error_notice_space_or_new_activation_cancels_without_replaying(self):
        for action in ("space", "new"):
            with self.subTest(action=action):
                self.events.clear()
                runtime, host, _, _ = self.create(host=FakeHost(auto_drain=False), answers=self.failing_answers())
                runtime.error_clip = self.bank().clips[0]
                turn = self.turn()
                runtime.start(turn)
                self.assertTrue(wait_until(lambda: self.has("error_notice")))
                output_id = host.active
                if action == "space":
                    runtime.stop_voice()
                    self.assertTrue(wait_until(lambda: self.has("_response_complete")))
                else:
                    runtime.start(self.turn(2))
                    self.assertTrue(wait_until(lambda: turn.cancelled))
                self.assertTrue(wait_until(lambda: output_id in host.cancels))
                self.assertEqual(sum(e["event"] == "error_notice" and e.get("playing")
                                     and e["id"] == 1 for e in self.events), 1)
                runtime.close()

    def test_voice_failure_uses_local_notice_without_retrying_tts(self):
        runtime, _, _, _ = self.create(voice=Voice(error=True))
        runtime.error_clip = self.bank().clips[0]
        runtime.start(self.turn())
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(self.has("answer", "done"))
        self.assertTrue(self.has("voice", "error"))
        self.assertTrue(self.has("error_notice"))
        self.assertEqual(self.events[-1]["outcome"], "voice_error")

    def test_disabled_or_suppressed_voice_does_not_play_error_notice(self):
        for mode in ("disabled", "suppressed"):
            self.events.clear()
            runtime, host, _, _ = self.create(answers=self.failing_answers())
            runtime.error_clip = self.bank().clips[0]
            turn = self.turn()
            if mode == "disabled":
                runtime.voice = None
            else:
                turn.suppressed = True
            runtime.start(turn)
            self.assertTrue(wait_until(lambda: self.has("_response_complete")))
            self.assertFalse(host.writes)
            self.assertFalse(self.has("error_notice"))
            runtime.close()

    def test_farewell_ignores_stale_requests_and_space_cancels_playback(self):
        clip = dict(self.bank().clips[0], purpose="farewell")
        runtime, host, _, _ = self.create(host=FakeHost(auto_drain=False), bank=WaitingAudioBank([clip]))
        runtime.farewell(1, lambda: False)
        asyncio.run_coroutine_threadsafe(asyncio.sleep(.05), runtime.loop).result(1)
        self.assertFalse(host.begins)
        runtime.farewell(1, lambda: True)
        self.assertTrue(wait_until(lambda: self.has("farewell_started")))
        runtime.stop_voice()
        self.assertTrue(wait_until(lambda: bool(host.cancels)))
        self.assertFalse(self.has("_response_complete"))

    def test_farewell_uses_pending_group_after_clarification(self):
        base = self.bank().clips[0]
        answered = dict(base, id="answered", purpose="farewell", outcome="answered", label="Então é isso.")
        pending = dict(base, id="pending", purpose="farewell", outcome="incomplete", label="Falta um detalhe.")
        runtime, _, _, _ = self.create(bank=WaitingAudioBank([answered, pending]))
        runtime.farewell(1, lambda: True, kind="incomplete")
        self.assertTrue(wait_until(lambda: self.has("voice", "done")))
        message = next(e["message"] for e in self.events if e["event"] == "farewell_started")
        self.assertEqual(message, "Falta um detalhe.")

    def test_failed_tool_does_not_select_a_success_farewell(self):
        for tool in ("web", "play_tv"):
            with self.subTest(tool=tool):
                class FailedTool(Answers):
                    async def stream(self, question, history):
                        yield dict(event="research", tool=tool, phase="searching")
                        yield dict(event="research", tool=tool, phase="error")
                        yield "Não consegui concluir o pedido."
                self.events.clear()
                runtime, _, _, _ = self.create(answers=FailedTool())
                runtime.start(self.turn())
                self.assertTrue(wait_until(lambda: self.has("_response_complete")))
                complete = next(e for e in self.events if e["event"] == "_response_complete")
                self.assertIsNone(complete["farewell_kind"])
                runtime.close()

    def test_answer_runtime_forwards_the_turn_conversation_id(self):
        contexts = []

        class ContextAnswers(Answers):
            async def stream(self, question, history, conversation_id=None):
                contexts.append((question, history, conversation_id))
                yield "Resposta."

        runtime, _, _, _ = self.create(answers=ContextAnswers())
        turn = self.turn()
        turn.conversation_id = "a" * 32
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual(contexts, [(turn.question, turn.history, turn.conversation_id)])
        self.assertTrue(self.has("answer", "done"))

    def test_research_notice_waits_for_first_preset_and_precedes_reply_without_overlap(self):
        release = threading.Event()
        runtime, host, _, voice = self.create(host=FakeHost(False), answers=ResearchAnswers(release),
                                              bank=self.bank(research=True))
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("voice", "waiting")))
        first = host.begins[0]
        self.assertTrue(self.has("research", "searching"))
        self.assertFalse(self.has("research", "done"))
        self.assertEqual(host.begins, [first])
        host.drain(first)
        self.assertTrue(wait_until(lambda: len(host.begins) == 2))
        second = host.begins[1]
        self.assertTrue(wait_until(lambda: "research_preset_started" in turn.metrics.marks))
        self.assertLess(turn.metrics.marks["preset_drained"], turn.metrics.marks["research_preset_started"])
        release.set()
        self.assertTrue(wait_until(lambda: self.has("answer", "done")))
        self.assertTrue(self.has("research", "done"))
        self.assertEqual(host.begins, [first, second])
        host.drain(second)
        self.assertTrue(wait_until(lambda: self.has("voice", "playing")))
        final = host.begins[2]
        self.assertTrue(wait_until(lambda: final in host.finishes))
        host.drain(final)
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual(turn.text, "Resposta pesquisada.")
        self.assertEqual(voice.text, ["Resposta pesquisada."])
        self.assertEqual(sum(e.get("message", "").startswith("Vou ampliar") for e in self.events), 1)
        self.assertEqual(len(host.begins), 3)

    def test_ready_answer_skips_research_notice_while_first_preset_drains(self):
        release = threading.Event()
        runtime, host, _, _ = self.create(host=FakeHost(False), answers=ResearchAnswers(release),
                                          bank=self.bank(research=True))
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("voice", "waiting")))
        first = host.begins[0]
        release.set()
        self.assertTrue(wait_until(lambda: self.has("answer", "done")))
        host.drain(first)
        self.assertTrue(wait_until(lambda: self.has("voice", "playing")))
        self.assertNotIn("research_preset_started", turn.metrics.marks)
        reply = host.begins[1]
        self.assertTrue(wait_until(lambda: reply in host.finishes))
        host.drain(reply)
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual(len(host.begins), 2)

    def test_research_started_after_first_preset_can_announce_once(self):
        release, start_research = threading.Event(), threading.Event()
        runtime, host, _, _ = self.create(answers=ResearchAnswers(release, start_research),
                                          bank=self.bank(research=True))
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: "preset_drained" in turn.metrics.marks))
        self.assertFalse(self.has("research"))
        self.assertEqual(len(host.begins), 1)
        start_research.set()
        self.assertTrue(wait_until(lambda: "research_preset_drained" in turn.metrics.marks))
        self.assertEqual(len(host.begins), 2)
        release.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual(len(host.begins), 3)

    def test_tts_connection_waits_for_reply_text_while_research_uses_local_presets(self):
        release = threading.Event()
        class TrackingVoice(Voice):
            calls = 0
            async def stream(self, text):
                self.calls += 1
                async for pcm in super().stream(text):
                    yield pcm
        voice = TrackingVoice()
        runtime, host, _, _ = self.create(answers=ResearchAnswers(release), voice=voice,
                                          bank=self.bank(research=True))
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: "research_preset_drained" in turn.metrics.marks))
        self.assertEqual(len(host.begins), 2)
        self.assertEqual(voice.calls, 0)
        self.assertEqual(voice.text, [])
        release.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual(voice.calls, 1)
        self.assertEqual(voice.text, ["Resposta pesquisada."])
        self.assertEqual(len(host.begins), 3)

    def test_space_suppresses_research_notice_but_keeps_research_and_answer(self):
        release = threading.Event()
        runtime, host, answers, _ = self.create(host=FakeHost(False), answers=ResearchAnswers(release),
                                               bank=self.bank(research=True))
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("voice", "waiting")))
        runtime.stop_voice()
        self.assertTrue(wait_until(lambda: host.active is None and turn.suppressed))
        release.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(self.has("research", "done"))
        self.assertTrue(self.has("answer", "done"))
        self.assertFalse(answers.cancelled.is_set())
        self.assertEqual(len(host.begins), 1)
        self.assertNotIn("research_preset_started", turn.metrics.marks)

    def test_cancel_during_research_notice_stops_network_and_current_audio(self):
        release = threading.Event()
        runtime, host, answers, _ = self.create(host=FakeHost(False), answers=ResearchAnswers(release),
                                               bank=self.bank(research=True))
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("voice", "waiting")))
        host.drain(host.begins[0])
        self.assertTrue(wait_until(lambda: "research_preset_started" in turn.metrics.marks))
        research_id = host.begins[1]
        runtime.cancel()
        self.assertTrue(wait_until(lambda: turn.cancelled and host.active is None))
        self.assertTrue(answers.cancelled.wait(1))
        self.assertIn(research_id, host.cancels)
        release.set()
        self.assertFalse(self.has("answer", "done"))
        self.assertFalse(self.has("voice", "playing"))
        self.assertEqual(len(host.begins), 2)

    def test_failed_research_skips_announcement_and_no_voice_still_reports_research(self):
        release = threading.Event()
        runtime, host, _, _ = self.create(answers=ResearchAnswers(release, research_phase="error"),
                                          bank=self.bank(research=True))
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: "preset_drained" in turn.metrics.marks))
        release.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(self.has("research", "error"))
        self.assertNotIn("research_preset_started", turn.metrics.marks)
        self.assertEqual(len(host.begins), 2)
        events = []
        text_runtime = ResponseRuntime(FakeHost(), ResearchAnswers(release), None, self.bank(research=True),
                                       lambda event, **fields: events.append(dict(event=event, **fields)))
        self.addCleanup(text_runtime.close)
        text_runtime.start(self.turn(2))
        self.assertTrue(wait_until(lambda: any(e["event"] == "_response_complete" for e in events)))
        self.assertEqual([e["phase"] for e in events if e["event"] == "research"], ["searching", "done"])
        self.assertFalse(any(e["event"] == "voice" for e in events))

    def test_error_after_original_preset_does_not_hang_waiting_for_research(self):
        release = threading.Event()
        class FailingAnswers(Answers):
            async def stream(self, question, history):
                await gate(release)
                raise RuntimeError("private error")
                yield ""
        runtime, host, _, _ = self.create(answers=FailingAnswers(), bank=self.bank(research=True))
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: "preset_drained" in turn.metrics.marks))
        release.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(self.has("answer", "error"))
        self.assertEqual(len(host.begins), 1)

    def test_audio_starts_before_llm_finishes_and_tags_never_leak_to_display(self):
        release = threading.Event()
        runtime, host, answers, voice = self.create(answers=Answers(release))
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("voice", "playing")))
        self.assertFalse(self.has("answer", "done"))
        self.assertTrue(host.writes)
        self.assertTrue(any("[proud," in part for part in voice.text))
        self.assertFalse(any("[procla" in e.get("text", "") for e in self.events))
        release.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(self.has("voice", "done"))
        self.assertEqual(turn.text, "Primeira frase. Segunda frase.")
        self.assertEqual(len(host.begins), 1)
        self.assertIsNone(host.active)
        self.assertLess(turn.metrics.marks["reply_started"], turn.metrics.marks["llm_done"])

    def test_space_stops_audio_but_allows_remaining_text_to_finish(self):
        release = threading.Event()
        runtime, host, answers, voice = self.create(answers=Answers(release))
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("voice", "playing")))
        runtime.stop_voice()
        self.assertTrue(wait_until(lambda: self.has("voice", "cancelled")))
        self.assertTrue(wait_until(lambda: host.active is None))
        self.assertFalse(answers.cancelled.is_set())
        release.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(self.has("answer", "done"))
        self.assertEqual(turn.text, "Primeira frase. Segunda frase.")
        self.assertFalse(self.has("voice", "done"))
        self.assertEqual(len(host.begins), 1)

    def test_new_request_cancels_blocked_network_and_old_audio_without_waiting(self):
        release = threading.Event()
        runtime, host, answers, voice = self.create(answers=Answers(release))
        old, new = self.turn(), self.turn(2, "novo")
        runtime.start(old)
        self.assertTrue(wait_until(lambda: self.has("voice", "playing")))
        runtime.start(new)
        self.assertTrue(wait_until(lambda: self.has("_response_complete", request_id=2)))
        self.assertTrue(answers.cancelled.is_set())
        self.assertTrue(old.cancelled)
        self.assertFalse(self.has("answer", "done", request_id=1))
        self.assertFalse(self.has("voice", "done", request_id=1))
        self.assertTrue(self.has("voice", "done", request_id=2))
        self.assertIsNone(host.active)

    def test_preset_drains_completely_before_ready_reply_starts(self):
        release = threading.Event()
        class DelayedAnswers(Answers):
            async def stream(self, question, history):
                await gate(release)
                yield "Resposta pronta."
        bank = self.bank()
        runtime, host, _, voice = self.create(host=FakeHost(False), answers=DelayedAnswers(), bank=bank)
        runtime.start(self.turn())
        self.assertTrue(wait_until(lambda: self.has("voice", "waiting")))
        filler_id = host.begins[0]
        self.assertEqual(bank.last_id, "hmm")
        release.set()
        self.assertTrue(wait_until(lambda: self.has("answer", "done")))
        self.assertTrue(wait_until(lambda: voice.produced > 0))
        self.assertEqual(host.begins, [filler_id])
        self.assertFalse(self.has("voice", "playing"))
        host.drain(filler_id)
        self.assertTrue(wait_until(lambda: self.has("voice", "playing")))
        reply_id = host.begins[1]
        self.assertTrue(wait_until(lambda: reply_id in host.finishes))
        self.assertFalse(self.has("_response_complete"))
        host.drain(reply_id)
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual(len(host.begins), 2)

    def test_fast_complete_text_skips_preset_even_when_tts_is_still_waiting(self):
        release_voice = threading.Event()
        self.addCleanup(release_voice.set)
        class SlowVoice(Voice):
            async def stream(self, text):
                await gate(release_voice)
                async for pcm in super().stream(text):
                    yield pcm
        runtime, host, _, _ = self.create(bank=self.bank(delay=.01), voice=SlowVoice())
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("answer", "done")))
        self.assertTrue(turn.fast_text)
        asyncio.run_coroutine_threadsafe(asyncio.sleep(.4), runtime.loop).result(1)
        self.assertFalse(self.has("voice", "waiting"))
        self.assertFalse(host.begins)
        release_voice.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual(len(host.begins), 1)

    def test_fast_first_fragment_does_not_suppress_preset_for_slow_complete_text(self):
        release_text, release_voice = threading.Event(), threading.Event()
        self.addCleanup(release_text.set)
        self.addCleanup(release_voice.set)
        class SlowVoice(Voice):
            async def stream(self, text):
                await gate(release_voice)
                async for pcm in super().stream(text):
                    yield pcm
        runtime, _, _, _ = self.create(bank=self.bank(delay=.01), answers=Answers(release_text), voice=SlowVoice())
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: bool(turn.text)))
        self.assertFalse(self.has("answer", "done"))
        self.assertTrue(wait_until(lambda: self.has("voice", "waiting")))
        release_text.set()
        self.assertTrue(wait_until(lambda: self.has("answer", "done")))
        self.assertFalse(turn.fast_text)
        release_voice.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))

    def test_fast_reply_skips_pending_preset(self):
        bank = self.bank(delay=10)
        runtime, host, _, _ = self.create(bank=bank)
        runtime.start(self.turn())
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertFalse(self.has("voice", "waiting"))
        self.assertIsNone(bank.last_id)
        self.assertEqual(len(host.begins), 1)

    def failed_reply_during_preset(self, failure):
        release = threading.Event()

        class DelayedAnswers(Answers):
            async def stream(self, question, history):
                await gate(release)
                if failure == "llm":
                    raise RuntimeError("Falha simulada do LLM")
                yield "Resposta escrita disponível."

        class VoiceFailsBeforeAudio(Voice):
            async def stream(self, text):
                async for part in text:
                    raise RuntimeError("Falha simulada antes do primeiro PCM")
                if False:
                    yield PCM

        runtime, host, _, _ = self.create(host=FakeHost(False), answers=DelayedAnswers(),
                                           voice=VoiceFailsBeforeAudio(), bank=self.bank())
        runtime.start(self.turn())
        self.assertTrue(wait_until(lambda: self.has("voice", "waiting")))
        preset_id = host.begins[0]
        self.assertTrue(wait_until(lambda: preset_id in host.finishes))
        release.set()
        self.assertTrue(wait_until(lambda: self.has("answer" if failure == "llm" else "voice", "error")))
        self.assertEqual(host.active, preset_id)
        self.assertNotIn(preset_id, host.cancels)
        self.assertFalse(self.has("_response_complete"))
        return runtime, host, preset_id

    def test_tts_error_before_first_audio_preserves_started_preset_until_drained(self):
        _, host, preset_id = self.failed_reply_during_preset("tts")
        self.assertTrue(self.has("answer", "done"))
        host.drain(preset_id)
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual(host.begins, [preset_id])
        complete = next(e for e in self.events if e["event"] == "_response_complete")
        self.assertEqual(complete["outcome"], "voice_error")
        self.assertFalse(self.has("voice", "playing"))

    def test_llm_error_preserves_started_preset_until_drained(self):
        _, host, preset_id = self.failed_reply_during_preset("llm")
        host.drain(preset_id)
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertEqual(host.begins, [preset_id])
        complete = next(e for e in self.events if e["event"] == "_response_complete")
        self.assertEqual(complete["outcome"], "answer_error")
        self.assertFalse(self.has("answer", "done"))

    def test_space_can_cancel_preset_drain_after_tts_error(self):
        runtime, host, preset_id = self.failed_reply_during_preset("tts")
        runtime.stop_voice()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertIn(preset_id, host.cancels)
        self.assertIsNone(host.active)
        self.assertTrue(self.has("voice", "cancelled"))
        self.assertTrue(self.has("answer", "done"))
        self.assertEqual(host.begins, [preset_id])

    def test_synthesis_failure_after_audio_preserves_text_and_does_not_retry(self):
        runtime, host, answers, voice = self.create(voice=Voice(error=True))
        runtime.start(self.turn())
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(self.has("answer", "done"))
        self.assertTrue(self.has("voice", "error"))
        self.assertFalse(self.has("voice", "done"))
        self.assertNotIn("detalhe privado", str(self.events))
        self.assertEqual(len(host.begins), 1)
        self.assertEqual(len(answers.calls), 1)
        self.assertIsNone(host.active)

    def test_llm_failure_cancels_incomplete_voice_and_keeps_partial_text(self):
        runtime, host, _, _ = self.create(answers=Answers(error=True))
        runtime.start(self.turn())
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(self.has("answer", "error"))
        self.assertTrue(self.has("voice", "cancelled"))
        self.assertFalse(self.has("answer", "done"))
        errors = [e for e in self.events if e.get("phase") == "error"]
        self.assertEqual(errors[0]["text"], "Primeira frase.")
        self.assertNotIn("detalhe privado", str(self.events))
        self.assertTrue(wait_until(lambda: host.active is None))

    def test_backpressure_bounds_tts_while_preset_owns_output_and_cancel_unblocks(self):
        release = threading.Event()
        class DelayedAnswers(Answers):
            async def stream(self, question, history):
                await gate(release)
                yield "Resposta."
        runtime, host, _, voice = self.create(host=FakeHost(False), answers=DelayedAnswers(),
                                               voice=Voice(burst=100), bank=self.bank(), queue_chunks=2)
        turn = self.turn()
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("voice", "waiting")))
        release.set()
        self.assertTrue(wait_until(lambda: voice.produced >= 4))
        self.assertLessEqual(voice.produced, 4)
        runtime.cancel()
        self.assertTrue(wait_until(lambda: turn.cancelled and host.active is None))
        self.assertTrue(voice.finished.wait(1))
        self.assertFalse(self.has("voice", "done"))

    def test_tts_failure_with_full_text_queue_does_not_block_end_of_llm(self):
        release = threading.Event()
        sent = threading.Event()
        class ManyDeltas(Answers):
            async def stream(self, question, history):
                # Uma parte em processamento + a fila de64 deltas aguardando.
                for _ in range(65):
                    yield "palavra "
                sent.set()
        class DelayedFailure(Voice):
            async def stream(self, text):
                async for part in text:
                    await gate(release)
                    raise RuntimeError("TTS indisponível")
                    yield PCM
        runtime, _, _, _ = self.create(answers=ManyDeltas(), voice=DelayedFailure())
        runtime.start(self.turn())
        self.assertTrue(sent.wait(2))
        release.set()
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(self.has("answer", "done"))
        self.assertTrue(self.has("voice", "error"))

    def test_metrics_write_once_without_user_text(self):
        runtime, _, _, _ = self.create()
        turn = self.turn(text="conteúdo privado")
        runtime.start(turn)
        self.assertTrue(wait_until(lambda: self.has("_response_complete")))
        self.assertTrue(wait_until(lambda: turn.metrics.written))
        turn.metrics.finish("another")
        self.assertTrue(wait_until(lambda: Path(turn.metrics.path).is_file()
                                   and bool(Path(turn.metrics.path).read_text().strip())))
        text = Path(turn.metrics.path).read_text()
        rows = text.splitlines()
        self.assertEqual(len(rows), 1)
        self.assertNotIn("conteúdo privado", text)
        self.assertNotIn("Primeira frase", text)
        self.assertIn("reply_started", json.loads(rows[0])["marks_ms"])


class FakeRuntime:
    def __init__(self, host, answers, voice, bank, publish, queue_chunks=40):
        self.publish = publish
        self.output = type("Output", (), {"active_turn": None})()
        self.starts = []
        self.cancels = 0
        self.stops = 0
        self.closed = False
        self.farewells = []
        self.farewell_kinds = []
        self.error_notices = []

    def notify_error(self, turn):
        self.error_notices.append(turn)

    def farewell(self, request_id, valid, kind="answered"):
        self.farewells.append((request_id, valid))
        self.farewell_kinds.append(kind)

    def start(self, turn):
        self.starts.append(turn)

    def cancel(self):
        self.cancels += 1

    def stop_voice(self):
        self.stops += 1

    def close(self):
        self.closed = True


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.events, self.clock = [], [0.0]
        self.patch = patch("xupon.voice_interaction.turns.pipeline.ResponseRuntime", FakeRuntime)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.api = FakeApi()
        self.host = FakeHost()
        self.speaker_api = type('SpeakerApi', (), {
            'identify': lambda api, pcm, cancelled=None: dict(phase='known', speaker_id='locutor-teste', message='')
        })()
        def factory(api, emit, smart_turn):
            # Detecção semântica tem suite própria; aqui usamos captura real e STT falso.
            return CommandTranscriber(api, emit, capture, clock=lambda: self.clock[0])
        config = dict(followup_seconds=10, audio_queue_chunks=4,
                      metrics_file=str(Path(self.folder.name)/"metrics.jsonl"))
        self.memory = ConversationMemory(clock=lambda: self.clock[0])
        self.conversation = Conversation(lambda event, **fields: self.events.append(dict(event=event, **fields)),
                                         self.host, self.api, answers=object(), voice=object(), config=config,
                                         clock=lambda: self.clock[0], transcriber_factory=factory,
                                         onset=SpeechOnset(TaggedVad()), speaker_api=self.speaker_api,
                                         memory=self.memory)
        self.addCleanup(self.conversation.close)

    def complete_input(self, question="Pergunta"):
        self.conversation.transcriber._complete("done", text=question)

    def complete_reply(self, text="Resposta"):
        c = self.conversation
        c._publish("answer", id=c.id, phase="done", text=text)
        c._publish("_response_complete", id=c.id, outcome="done")
        c.poll()

    def test_registration_turns_open_capture_after_prompt_and_keep_names_out_of_chat(self):
        from xupon.features.people.profiles import PeopleStore
        from xupon.features.people.registration import READINGS
        c = self.conversation
        c.interview.store = PeopleStore(Path(self.folder.name) / 'people')
        c.interview.name_parser = lambda *args: dict(acao='nome', nome='Ana Silva')
        c.wake(0)
        c.interview.review_parser = lambda *args: dict(acao='usar')
        utterances = ['Xupon, quero cadastrar uma pessoa', 'Ana Silva', 'Sim']
        for text in READINGS:
            utterances.extend((text, 'Para mim ficou ótimo, vamos continuar.'))
        utterances.extend(('Nenhuma', 'jardim de casa'))
        for text in utterances:
            self.assertTrue(c.busy)
            c.feed(c.sequence + 1, VOICE_INPUT * 4)
            c._transcription('transcription', id=c.id, phase='capturing', text=text)
            self.complete_input(text)
            if c.interview.pending_result is not None:
                self.assertTrue(wait_until(lambda: not c.interview.pending_result.empty()))
                c.poll()
            self.assertTrue(c.runtime.starts[-1].local_reply)
            self.assertFalse(c.busy)
            self.complete_reply(c.runtime.starts[-1].local_reply)
        self.assertEqual(c.memory.records, [])
        self.assertNotIn('jardim de casa', str(self.events))
        self.assertEqual(len(c.interview.store.profiles()[0]['readings']), 3)

    def test_late_speaker_result_updates_current_turn_separately_from_history(self):
        c = self.conversation
        release = threading.Event()
        started = threading.Event()
        self.addCleanup(release.set)
        def identify(pcm, cancelled=None):
            started.set()
            release.wait(2)
            return dict(phase='known', speaker_id='locutor-teste', message='')
        self.speaker_api.identify = identify
        c.wake(0)
        c.feed(1, VOICE_INPUT * 4)
        self.complete_input('Pergunta')
        self.assertTrue(started.wait(1))
        self.assertEqual(c.runtime.starts[-1].question, 'Pergunta')
        self.assertEqual(c.runtime.starts[-1].history, [])
        self.assertFalse(any(e['event'] == 'speaker' and e['phase'] == 'known' for e in self.events))
        release.set()
        self.assertTrue(wait_until(lambda: not c.speakers.results.empty()))
        c.poll()
        event = [e for e in self.events if e['event'] == 'speaker'][-1]
        self.assertEqual(event['speaker_id'], 'locutor-teste')
        self.assertEqual(event['id'], c.id)
        previous_turn = c.runtime.starts[-1]
        self.assertEqual(previous_turn.speaker['speaker_id'], 'locutor-teste')
        c.wake(0)
        self.assertEqual(c.speaker_state['speaker_id'], '')
        c._publish('speaker', id=c.id - 1, phase='known', speaker_id='outra-voz', message='')
        self.assertEqual(c.speaker_state['speaker_id'], '')
        self.assertEqual(previous_turn.speaker['speaker_id'], 'locutor-teste')

    def test_speaker_events_from_previous_turn_are_rejected_and_input_loss_cancels_identity(self):
        c = self.conversation
        c.wake(0)
        c._publish('speaker', id=c.id, phase='known', speaker_id='antigo', message='')
        c.wake(0)
        c.poll()
        self.assertFalse(any(e.get('speaker_id') == 'antigo' for e in self.events))
        c.input_lost()
        c._publish('speaker', id=c.id, phase='known', speaker_id='antigo', message='')
        c.poll()
        self.assertFalse(any(e.get('speaker_id') == 'antigo' for e in self.events))
        self.assertIsNone(c.speakers.current)

    def test_speaker_error_callback_does_not_end_conversation(self):
        c = self.conversation
        c.wake(0)
        c._transcription('speaker', id=c.id, phase='error', speaker_id='', message='Falha de identificação')
        self.assertTrue(c.busy)
        self.assertFalse(c.metrics.written)
        self.complete_input('Pergunta')
        self.assertEqual(c.runtime.starts[-1].question, 'Pergunta')

    def test_followup_window_starts_after_playback_completion_and_expires_after_ten_seconds(self):
        c = self.conversation
        c.wake(0)
        self.complete_input()
        c._publish("answer", id=c.id, phase="done", text="Resposta")
        c.poll()
        self.assertIsNone(c.followup_deadline)
        self.clock[0] = 5
        c._publish("_response_complete", id=c.id, outcome="done")
        c.poll()
        self.assertEqual(c.followup_deadline, 15)
        self.assertEqual(self.events[-1]["remaining_seconds"], 10)
        self.clock[0] = 14.99
        c.poll()
        self.assertIsNotNone(c.followup_deadline)
        self.clock[0] = 15
        c.poll()
        self.assertIsNone(c.followup_deadline)
        self.assertEqual(len(c.history), 1)
        self.assertEqual(c.history[0]['question'], 'Pergunta')
        self.assertEqual(self.events[-1]["remaining_seconds"], 0)

    def test_farewell_occurs_once_only_on_expiry_and_keeps_conversation_context(self):
        c = self.conversation
        c.wake(0)
        self.complete_input()
        self.complete_reply()
        context = (self.memory.session_id, self.memory.expires_at, list(c.history))
        self.clock[0] = 9.99
        c.poll()
        self.assertFalse(c.runtime.farewells)
        self.clock[0] = 10
        c.poll()
        c.feed(1, SILENT_INPUT)
        c.poll()
        self.assertEqual(len(c.runtime.farewells), 1)
        request_id, valid = c.runtime.farewells[0]
        self.assertTrue(valid())
        c._publish("farewell_started", id=request_id, message="Por ora… é tudo.")
        c._publish("voice", id=request_id, phase="done")
        c.poll()
        self.assertIsNone(c.followup_deadline)
        self.assertEqual(context, (self.memory.session_id, self.memory.expires_at, c.history))
        c.wake(c.sequence)
        self.assertFalse(valid())

    def test_farewell_group_follows_latest_response_and_missing_group_is_silent(self):
        c = self.conversation
        for kind in ("incomplete", "answered", None):
            c.wake(c.sequence)
            self.complete_input()
            c._publish("answer", id=c.id, phase="done", text="Resposta")
            c._publish("_response_complete", id=c.id, outcome="done", farewell_kind=kind)
            c.poll()
            self.clock[0] += 11
            c.poll()
        self.assertEqual(c.runtime.farewell_kinds, ["incomplete", "answered"])

    def test_farewell_is_suppressed_after_space_voice_failure_or_input_loss(self):
        c = self.conversation
        for reason in ("space", "voice_error", "input_lost", "no_voice"):
            with self.subTest(reason=reason):
                c.voice_enabled = reason != "no_voice"
                c.wake(c.sequence)
                self.complete_input()
                c._publish("answer", id=c.id, phase="done", text="Resposta")
                c._publish("_response_complete", id=c.id, outcome="voice_error" if reason == "voice_error" else "done")
                c.poll()
                if reason == "space":
                    c.stop_voice()
                elif reason == "input_lost":
                    c.input_lost()
                self.clock[0] += 11
                c.poll()
                self.assertFalse(c.runtime.farewells)

    def test_followup_requires_confirmed_speech_and_preserves_preroll_in_stt_audio(self):
        c = self.conversation
        c.wake(0)
        self.complete_input()
        self.complete_reply()
        c.feed(1, SILENT_INPUT)
        c.feed(2, SILENT_INPUT)
        c.feed(3, VOICE_INPUT)
        self.assertEqual(c.id, 1)
        self.assertFalse(self.api.streams)
        c.feed(4, VOICE_INPUT)
        self.assertEqual(c.id, 2)
        self.assertTrue(c.busy)
        self.assertEqual(self.api.streams[0].audio, SILENT_INPUT * 2 + VOICE_INPUT * 2)
        starts = [e for e in self.events if e["event"] == "turn_started"]
        self.assertEqual(starts[-1]["trigger"], "followup")
        self.assertIsNone(c.followup_deadline)
        self.assertFalse(c.runtime.farewells)

    def test_speech_after_expired_deadline_cannot_start_a_followup_before_next_poll(self):
        c = self.conversation
        c.wake(0)
        self.complete_input()
        self.complete_reply()
        self.clock[0] = 10.1
        c.feed(1, VOICE_INPUT)
        c.feed(2, VOICE_INPUT)
        self.assertEqual(c.id, 1)
        self.assertIsNone(c.followup_deadline)
        self.assertFalse(self.api.streams)

    def test_word_started_before_deadline_can_finish_onset_confirmation_after_deadline(self):
        c = self.conversation
        c.wake(0)
        self.complete_input()
        self.complete_reply()
        self.clock[0] = 9.95
        c.feed(1, VOICE_INPUT)
        self.clock[0] = 10.03
        c.poll()
        self.assertIsNotNone(c.followup_deadline)
        c.feed(2, VOICE_INPUT)
        self.assertEqual(c.id, 2)

    def test_voice_topic_change_updates_uuid_timer_and_blocks_old_callbacks(self):
        c = self.conversation
        c.wake(0)
        self.complete_input("Informação antiga")
        self.complete_reply("Resposta antiga")
        self.assertFalse(any(e["event"] == "context_reset" for e in self.events))
        old = self.memory.session_id
        self.clock[0] = 57 * 60
        c.wake(c.sequence)
        self.complete_input("Xupon, quero falar de outra coisa. Qual é a capital do Japão?")
        turn = c.runtime.starts[-1]
        self.assertEqual(turn.history, [])
        self.assertNotEqual(turn.conversation_id, old)
        self.assertEqual(self.memory.remaining_seconds, 3600)
        c._publish("answer", id=1, phase="done", text="Callback antigo")
        c.poll()
        self.assertEqual(len(c.history), 1)
        self.assertNotIn("antigo", str(c.history))
        status = [e for e in self.events if e["event"] == "context"][-1]
        self.assertEqual(status["session_id"], turn.conversation_id)
        self.assertEqual(status["remaining_seconds"], 3600)
        resets = [e for e in self.events if e["event"] == "context_reset"]
        self.assertEqual(resets, [dict(event="context_reset", session_id=turn.conversation_id)])
        self.assertLess(self.events.index(status), self.events.index(resets[0]))
        c.poll()
        c._transcription("transcription", id=c.id, phase="done", text="Vamos mudar de assunto")
        self.assertEqual(len([e for e in self.events if e["event"] == "context_reset"]), 1)

    def test_all_turns_survive_listening_window_and_expiration_starts_new_context(self):
        c = self.conversation
        for number in range(1, 8):
            c.wake(c.sequence)
            self.complete_input(f"Pergunta {number}")
            self.complete_reply(f"Resposta {number}")
        self.assertEqual([e["question"] for e in c.history], [f'Pergunta {i}' for i in range(1, 8)])
        c.wake(c.sequence)
        self.complete_input("Seguinte")
        history = c.runtime.starts[-1].history
        self.assertEqual(len(history), 14)
        self.assertEqual(history[0]["text"], "Pergunta 1")
        self.complete_reply()
        self.clock[0] = 11
        c.poll()
        c.wake(c.sequence)
        self.complete_input("Ainda a mesma conversa")
        self.assertEqual(len(c.runtime.starts[-1].history), 16)
        self.complete_reply()
        session_id = self.memory.session_id
        self.clock[0] = 3600
        c.poll()
        self.assertFalse(c.history)
        c.wake(c.sequence)
        self.complete_input("Outra conversa")
        self.assertEqual(c.runtime.starts[-1].history, [])
        self.assertNotEqual(self.memory.session_id, session_id)
        self.assertEqual(c.runtime.starts[-1].conversation_id, self.memory.session_id)
        self.assertNotEqual(c.runtime.starts[-1].conversation_id, c.runtime.starts[-2].conversation_id)
        self.assertEqual(self.memory.expires_at, 7200)

    def test_context_begins_on_first_question_and_57_minute_interaction_extends_to_77(self):
        c = self.conversation
        c.wake(0)
        self.assertFalse(self.memory.session_id)
        self.complete_input('')
        self.assertFalse(self.memory.session_id)
        c.wake(0)
        self.complete_input('Lembre da minha pergunta')
        self.complete_reply('Lembro.')
        session_id = self.memory.session_id
        self.assertEqual(self.memory.expires_at, 60 * 60)
        self.assertEqual(c.runtime.starts[-1].conversation_id, session_id)
        self.clock[0] = 5 * 60
        c.poll()
        c.wake(c.sequence)
        self.complete_input('Pergunta cedo')
        self.complete_reply()
        self.assertEqual(self.memory.expires_at, 60 * 60)
        self.clock[0] = 57 * 60
        c.poll()
        c.wake(c.sequence)
        self.assertEqual(self.memory.expires_at, 60 * 60)
        self.complete_input('Continua o que conversamos')
        self.assertEqual(self.memory.expires_at, 77 * 60)
        self.assertEqual(self.memory.session_id, session_id)
        self.assertTrue(all(turn.conversation_id == session_id for turn in c.runtime.starts))
        self.assertEqual(c.runtime.starts[-1].history[0]['text'], 'Lembre da minha pergunta')
        self.complete_reply()
        self.clock[0] = 60 * 60
        c.poll()
        self.assertTrue(c.history)
        self.clock[0] = 77 * 60
        c.poll()
        self.assertFalse(c.history)
        context = [e for e in self.events if e['event'] == 'context'][-1]
        self.assertFalse(context['active'])
        self.assertEqual(context['remaining_seconds'], 0)

    def test_empty_capture_and_stt_error_preserve_memory_without_extending_it(self):
        c = self.conversation
        c.wake(0)
        self.complete_input('Primeira pergunta')
        self.complete_reply('Primeira resposta')
        self.clock[0] = 57 * 60
        c.wake(c.sequence)
        self.complete_input('')
        self.assertEqual(self.memory.expires_at, 3600)
        c.wake(c.sequence)
        c.transcriber._complete('error', message='Sem conexão')
        self.assertEqual(len(c.runtime.error_notices), 1)
        self.assertEqual(c.runtime.error_notices[0].id, c.id)
        self.assertEqual(self.memory.expires_at, 3600)
        self.assertEqual(c.history[0]['answer'], 'Primeira resposta')

    def test_question_remains_in_context_when_gemini_fails(self):
        c = self.conversation
        c.wake(0)
        self.complete_input('Esta pergunta não pode sumir')
        c._publish('answer', id=c.id, phase='error', text='', message='Falha de rede')
        c._publish('_response_complete', id=c.id, outcome='answer_error')
        c.poll()
        self.assertEqual(c.history[0]['question'], 'Esta pergunta não pode sumir')
        self.assertEqual(c.history[0]['answer'], '')
        c.wake(c.sequence)
        self.complete_input('Tente responder de novo')
        self.assertEqual(c.runtime.starts[-1].history[0]['text'], 'Esta pergunta não pode sumir')

    def test_duplicate_final_transcript_does_not_extend_deadline_or_add_a_question(self):
        c = self.conversation
        c.wake(0)
        self.complete_input('Pergunta única')
        self.complete_reply()
        self.clock[0] = 57 * 60
        c._transcription('transcription', id=c.id, phase='done', text='Pergunta única')
        self.assertEqual(len(c.history), 1)
        self.assertEqual(len(c.runtime.starts), 1)
        self.assertEqual(self.memory.expires_at, 3600)

    def test_memory_is_flushed_even_if_runtime_shutdown_fails(self):
        c = self.conversation
        saved = Path(self.folder.name) / 'conversation.json'
        c.memory.close()
        c.memory = ConversationMemory(saved, clock=lambda: self.clock[0])
        c.wake(0)
        self.complete_input('Pergunta persistida antes de sair')
        self.complete_reply('Resposta persistida')
        with patch.object(c.runtime, 'close', side_effect=RuntimeError('Falha na saída')):
            with self.assertRaises(RuntimeError):
                c.close()
        restored = ConversationMemory(saved, clock=lambda: self.clock[0])
        self.addCleanup(restored.close)
        self.assertEqual(restored.records[0]['question'], 'Pergunta persistida antes de sair')
        self.assertEqual(restored.records[0]['answer'], 'Resposta persistida')

    def test_interruption_marks_context_and_stale_results_cannot_change_current_turn(self):
        c = self.conversation
        c.wake(0)
        self.complete_input()
        c._publish("answer", id=1, phase="generating", text="Metade da resposta")
        c.poll()
        c.wake(c.sequence)
        self.assertEqual(c.id, 2)
        self.assertIn("interrompida", c.history[-1]["answer"])
        before = list(self.events)
        c._publish("answer", id=1, phase="done", text="Resposta antiga inteira")
        c._publish("voice", id=1, phase="playing")
        c._publish("_response_complete", id=1, outcome="done")
        c.poll()
        self.assertEqual(self.events, before)
        self.assertEqual(c.answer, "")
        self.assertIsNone(c.followup_deadline)

    def test_space_preserves_text_generation_and_marks_answer_not_fully_heard(self):
        c = self.conversation
        c.wake(0)
        self.complete_input()
        c.stop_voice()
        self.assertTrue(c.response_active)
        self.assertEqual(c.runtime.stops, 1)
        self.complete_reply("Resposta escrita completa")
        self.assertIn("Resposta escrita completa", c.history[-1]["answer"])
        self.assertIn("não presuma", c.history[-1]["answer"])

    def test_device_loss_cancels_pending_work_but_keeps_conversation_memory(self):
        c = self.conversation
        c.wake(0)
        self.complete_input()
        self.complete_reply()
        c.runtime.output.active_turn = 1
        self.host.waiting = True
        c.input_lost()
        self.assertEqual(len(c.history), 1)
        self.assertEqual(c.history[0]['question'], 'Pergunta')
        self.assertIsNone(c.followup_deadline)
        self.assertFalse(c.response_active)
        self.assertFalse(c.wake(c.sequence))
        self.assertEqual(self.events[-1]["phase"], "cancelled")
        self.host.waiting = False
        self.assertTrue(c.wake(c.sequence))

    def test_device_loss_ends_partial_answer_and_rejects_same_turn_late_results(self):
        c = self.conversation
        c.wake(0)
        self.complete_input()
        c._publish("answer", id=c.id, phase="generating", text="Resposta parcial")
        c.poll()
        self.assertTrue(c.response_active)
        c.input_lost()
        errors = [event for event in self.events if event["event"] == "answer"
                  and event.get("phase") == "error"]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["text"], "Resposta parcial")
        before = list(self.events)
        c._publish("answer", id=c.id, phase="done", text="Resposta antiga completa")
        c._publish("voice", id=c.id, phase="playing")
        c._publish("_response_complete", id=c.id, outcome="done")
        c.poll()
        self.assertEqual(self.events, before)
        self.assertEqual(c.answer, "Resposta parcial")
        self.assertFalse(c.response_active)
        self.assertEqual(len(c.history), 1)
        self.assertIn('Resposta parcial', c.history[0]['answer'])
        self.assertIn('interrompida', c.history[0]['answer'])
        self.assertIsNone(c.followup_deadline)
        rows = [json.loads(line) for line in Path(self.folder.name, "metrics.jsonl").read_text().splitlines()]
        self.assertEqual(rows[-1]["outcome"], "input_lost")
        self.assertTrue(c.wake(c.sequence))
        self.complete_input("Pedido novo")
        self.complete_reply("Resposta nova")
        self.assertEqual(c.answer, "Resposta nova")
        self.assertIsNotNone(c.followup_deadline)

    def test_wake_phrase_only_in_followup_rearms_after_old_capture_is_closed(self):
        c = self.conversation
        c.wake(0)
        self.complete_input("Primeiro pedido")
        self.complete_reply("Primeira resposta")
        c.feed(1, VOICE_INPUT)
        c.feed(2, VOICE_INPUT)
        self.assertTrue(c.busy)
        followup_id = c.id
        calls_before = len(c.runtime.starts)
        self.complete_input("Xupon.")
        # _complete emits synchronously and closes the current capture afterward.
        # Rearming from its callback would create a capture that close() erases.
        self.assertFalse(c.busy)
        self.assertEqual(len(c.runtime.starts), calls_before)
        c.poll()
        self.assertTrue(c.busy)
        self.assertGreater(c.id, followup_id)
        self.assertEqual(c.transcriber.request_id, c.id)
        self.assertEqual(c.transcriber.capture.elapsed_ms, 0)
        self.assertEqual(c.history[-1]["question"], "Primeiro pedido")
        self.assertIsNone(c.followup_deadline)
        self.complete_input("Segundo pedido")
        self.assertEqual(c.runtime.starts[-1].question, "Segundo pedido")
        self.assertEqual(c.runtime.starts[-1].history[0]["text"], "Primeiro pedido")

    def test_new_wake_prefix_is_removed_without_truncating_other_words(self):
        for spoken, expected in [('Xupon, quanto é dois mais dois?', 'quanto é dois mais dois?'),
                                 ('Xuponinho é um nome?', 'Xuponinho é um nome?')]:
            c = self.conversation
            c.wake(c.sequence)
            self.complete_input(spoken)
            self.assertEqual(c.runtime.starts[-1].question, expected)
            self.complete_reply('Resposta')

    def test_wake_is_allowed_during_output_only_with_echo_cancellation(self):
        c = self.conversation
        c.runtime.output.active_turn = 1
        self.assertFalse(c.suppress_wake)
        self.host.supports_barge_in = False
        self.assertTrue(c.suppress_wake)

    def test_empty_capture_never_calls_llm_and_closes_conversation(self):
        c = self.conversation
        c.wake(0)
        self.complete_input("")
        self.assertFalse(c.runtime.starts)
        self.assertIsNone(c.followup_deadline)
        self.assertFalse(c.history)


if __name__ == "__main__":
    unittest.main()
