import asyncio
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch
import wave

import httpx

from xupon.conversation.memory import ConversationMemory
from xupon.voice_interaction.turns.pipeline import Conversation, Metrics, ResponseRuntime, SpeechOnset, Turn
from xupon.adapters.llm.gemini.streaming import GoogleStreamingAnswers
from test_pipeline import Answers, FakeHost, FakeRuntime, PCM, Voice, wait_until
from test_streaming import BytesStream, event
from test_transcription import FakeApi, SILENCE, VOICE, TaggedVad, capture
from xupon.voice_interaction.speech_input.transcription import CommandTranscriber, unfinished_thought
from xupon.voice_interaction.speech_output.waiting_audio import WaitingAudioBank
from xupon.conversation.ports import AnswerError
from xupon.conversation.tool_dispatch import RESPONSE_FUNCTION


def response_event(text, kind="esclarecimento"):
    data = {"candidates": [{"content": {"parts": [{"functionCall": {
        "name": RESPONSE_FUNCTION, "args": {"tipo": kind, "texto": text}}}]}, "finishReason": "STOP"}]}
    return ("data: " + json.dumps(data) + "\n\n").encode()


class Detector:
    def __init__(self, probability):
        self.probability = probability
        self.result = None

    def reset(self):
        self.result = None

    def poll(self):
        result, self.result = self.result, None
        return result

    def submit(self, token, audio):
        self.result = dict(token=token, probability=self.probability, duration_ms=1, error="")

    def close(self, **kwargs):
        pass


class ListeningTests(unittest.TestCase):
    def setUp(self):
        self.events, self.now = [], 0.0
        self.api = FakeApi()
        self.worker = CommandTranscriber(
            self.api, lambda name, **fields: self.events.append(dict(event=name, **fields)),
            capture, clock=lambda: self.now, listening_feedback=True)
        self.worker.smart_turn = True
        self.worker.turn_detector = Detector(.9)
        self.addCleanup(self.worker.shutdown)
        self.worker.start(1, 0)

    def feed(self, pcm, frames):
        for _ in range(frames):
            self.now += .032
            self.worker.feed(self.worker.last_sequence + 1, pcm)
            self.worker.poll()

    def partial(self, text):
        self.api.streams[-1].callback(dict(kind="partial", text=text))
        self.worker.poll()

    def test_conservative_text_hints_do_not_treat_short_answers_as_fragments(self):
        for text in ("com com uma dúvida em... é...", "Tenho uma dúvida", "Eu queria",
                     "Xupon, uma dúvida em.", "é...", "Me ajuda com"):
            with self.subTest(text=text):
                self.assertTrue(unfinished_thought(text))
        for text in ("Sim", "Não", "Ok", "Pode continuar", "Qual a capital do Brasil?",
                     "Quanto é dois mais dois?", "O que é?", "Meu nome é Alex"):
            with self.subTest(text=text):
                self.assertFalse(unfinished_thought(text))

    def test_fragment_keeps_same_stream_open_after_attention_and_clarifies_at_eight_seconds(self):
        self.feed(VOICE, 20)
        self.partial("com com uma dúvida em... é...")
        self.feed(SILENCE, 78)  # 2496 ms: ainda não deve falar.
        self.assertFalse(any(e["event"] == "listening_feedback" for e in self.events))
        self.feed(SILENCE, 1)  # Primeiro bloco após 2,5 s.
        attention = [e for e in self.events if e["event"] == "listening_feedback"]
        self.assertEqual(len(attention), 1)
        self.assertFalse(self.api.streams[0].finished)
        self.assertFalse(self.worker.capture.done)
        self.feed(SILENCE, 78)  # 2496 ms desde o aviso: ainda não pode repetir.
        self.assertEqual(sum(e["event"] == "listening_feedback" for e in self.events), 1)
        self.feed(SILENCE, 1)
        self.assertEqual(sum(e["event"] == "listening_feedback" for e in self.events), 2)
        self.feed(SILENCE, 91)  # 7968 ms de pausa no total.
        self.assertFalse(self.worker.capture.done)
        attention = [e for e in self.events if e["event"] == "listening_feedback"]
        self.assertEqual(len(attention), 3)
        self.assertFalse(any(e["event"] == "waiting_beep" for e in self.events))
        self.feed(SILENCE, 1)
        self.assertTrue(self.api.streams[0].finished)
        self.assertEqual(self.worker.capture.reason, "hesitation")
        self.assertEqual(len(self.api.streams), 1)

    def test_resuming_speech_renews_pause_and_completed_question_finishes_quickly(self):
        self.feed(VOICE, 20)
        self.partial("Uma dúvida em")
        self.feed(SILENCE, 180)
        self.feed(VOICE, 20)
        self.partial("Uma dúvida em relação ao tempo de espera: como funciona?")
        self.assertEqual(self.worker.capture.silence_ms, 0)
        self.feed(SILENCE, 20)
        self.assertTrue(self.worker.capture.done)
        self.assertEqual(self.worker.capture.reason, "semantic")

    def test_incomplete_prosody_also_grants_time_without_a_keyword(self):
        self.worker.turn_detector.probability = .1
        self.feed(VOICE, 20)
        self.partial("Eu estava pensando naquela viagem")
        self.feed(SILENCE, 100)
        self.assertFalse(self.worker.capture.done)
        self.assertTrue(any(e["event"] == "listening_feedback" for e in self.events))
        self.feed(SILENCE, 150)
        self.assertEqual(self.worker.capture.reason, "hesitation")

    def test_first_partial_can_arrive_after_the_normal_silence_limit(self):
        self.feed(VOICE, 20)
        self.feed(SILENCE, 85)
        self.assertFalse(self.worker.capture.done)
        self.partial("Uma dúvida em")
        self.feed(SILENCE, 50)
        self.assertFalse(self.worker.capture.done)

    def test_no_voice_does_not_trigger_attention_or_open_stt(self):
        self.feed(SILENCE, 157)
        self.assertFalse(self.api.streams)
        self.assertFalse(any(e["event"] == "listening_feedback" for e in self.events))
        self.assertFalse(self.worker.busy)

    def test_model_failure_keeps_text_based_hesitation_window(self):
        self.worker.turn_detector = None
        self.feed(VOICE, 20)
        self.partial("Tenho uma dúvida em")
        self.feed(SILENCE, 249)
        self.assertFalse(self.worker.capture.done)
        self.feed(SILENCE, 1)
        self.assertEqual(self.worker.capture.reason, "hesitation")

    def test_thinking_pause_is_not_mistaken_for_a_network_stall(self):
        self.feed(VOICE, 20)
        self.partial("uma dúvida em")
        self.feed(VOICE, 125)
        self.feed(SILENCE, 225)  # 11.2 s sem novas palavras, mas a pausa tem só 7.2 s.
        self.assertFalse(self.worker.capture.done)
        self.assertFalse(any(e.get("phase") == "error" for e in self.events))
        self.feed(SILENCE, 25)
        self.assertEqual(self.worker.capture.reason, "hesitation")


class AttentionAudioTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        path = Path(self.folder.name) / "attention.wav"
        with wave.open(str(path), "wb") as writer:
            writer.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            writer.writeframes(PCM)
        self.bank = WaitingAudioBank([dict(id="hmm", label="Hmm", path=path, purpose="listening")])
        self.events = []
        self.host = FakeHost(auto_drain=False)
        self.runtime = ResponseRuntime(self.host, Answers(), Voice(), self.bank,
                                       lambda name, **fields: self.events.append(dict(event=name, **fields)))
        self.addCleanup(self.runtime.close)

    def test_attention_is_cancelled_when_user_resumes_without_starting_a_response(self):
        valid = [True]
        self.runtime.attention(1, "pausa", lambda: valid[0])
        self.assertTrue(wait_until(lambda: any(e["event"] == "chime_played" for e in self.events)))
        self.assertIsNone(self.runtime.current)
        self.assertFalse(any(e["event"] in ("answer", "voice") for e in self.events))
        valid[0] = False
        self.assertTrue(wait_until(lambda: bool(self.host.cancels)))
        self.assertIsNone(self.host.active)

    def test_stale_attention_does_not_play(self):
        self.runtime.attention(1, "pausa", lambda: False)
        asyncio.run_coroutine_threadsafe(asyncio.sleep(.1), self.runtime.loop).result(1)
        self.assertFalse(self.host.begins)

    def test_spoken_attention_requires_echo_cancelled_full_duplex(self):
        self.host.supports_barge_in = False
        self.runtime.attention(1, "pausa", lambda: True)
        asyncio.run_coroutine_threadsafe(asyncio.sleep(.1), self.runtime.loop).result(1)
        self.assertFalse(self.host.begins)

    def test_cooldown_and_space_cancel_attention(self):
        self.runtime.attention(1, "pausa", lambda: True)
        self.assertTrue(wait_until(lambda: any(e["event"] == "chime_played" for e in self.events)))
        self.runtime.stop_voice()
        self.assertTrue(wait_until(lambda: bool(self.host.cancels)))
        self.runtime.attention(2, "outra pausa", lambda: True)
        asyncio.run_coroutine_threadsafe(asyncio.sleep(.1), self.runtime.loop).result(1)
        self.assertEqual(len(self.host.begins), 1)
        async def elapsed():
            self.runtime.last_chime = time.monotonic() - 2.6
        asyncio.run_coroutine_threadsafe(elapsed(), self.runtime.loop).result(1)
        self.runtime.attention(2, "nova pausa", lambda: True)
        self.assertTrue(wait_until(lambda: len(self.host.begins) == 2))

    def test_clarification_reaches_provider_without_ordinary_waiting_audio(self):
        calls = []
        class ClarifyingAnswers(Answers):
            async def stream(self, question, history, conversation_id=None, clarify=False):
                calls.append((question, conversation_id, clarify))
                await asyncio.sleep(.05)
                yield "Uma dúvida sobre o quê?"
        self.runtime.answers = ClarifyingAnswers()
        self.host.auto_drain = True
        self.bank.delay_s = 0
        self.bank.choose = Mock()
        self.runtime.start(Turn(1, "uma dúvida em", [], Metrics(1, "/dev/null"),
                                conversation_id="same-session", clarify=True))
        self.assertTrue(wait_until(lambda: any(e["event"] == "_response_complete" for e in self.events)))
        self.assertEqual(calls, [("uma dúvida em", "same-session", True)])
        self.bank.choose.assert_not_called()
        self.assertTrue(any(e["event"] == "voice" and e["phase"] == "done" for e in self.events))
        complete = next(e for e in self.events if e["event"] == "_response_complete")
        self.assertEqual(complete["farewell_kind"], "incomplete")

    def test_waiting_preset_stays_blocked_until_semantic_decision(self):
        for intent in ("clarify", "answer", "tool"):
            with self.subTest(intent=intent):
                started, release, decided = threading.Event(), threading.Event(), threading.Event()
                self.addCleanup(release.set)
                class DecidingAnswers(Answers):
                    supports_response_intent = True
                    async def stream(self, question, history, on_intent=None):
                        started.set()
                        while not release.is_set():
                            await asyncio.sleep(.01)
                        on_intent(intent)
                        decided.set()
                        await asyncio.sleep(.35)  # Isola a decisão da regra de texto pronto em <300 ms.
                        yield "Qual informação está faltando?" if intent == "clarify" else "Resposta."
                self.runtime.answers = DecidingAnswers()
                self.host.auto_drain = True
                self.bank.delay_s = 0
                self.bank.choose = Mock(return_value=None)
                turn = Turn(1, "Não, o que eu quero, bem, é fazeeer...", [], Metrics(1, "/dev/null"))
                self.events.clear()
                self.runtime.start(turn)
                self.assertTrue(started.wait(1))
                asyncio.run_coroutine_threadsafe(asyncio.sleep(.05), self.runtime.loop).result(1)
                self.bank.choose.assert_not_called()
                release.set()
                self.assertTrue(decided.wait(1))
                self.assertTrue(wait_until(lambda: any(e["event"] == "_response_complete" for e in self.events)))
                complete = next(e for e in self.events if e["event"] == "_response_complete")
                self.assertEqual(complete["farewell_kind"], "incomplete" if intent == "clarify" else "answered")
                if intent == "clarify":
                    self.bank.choose.assert_not_called()
                    self.assertTrue(turn.clarify)
                else:
                    self.bank.choose.assert_called_once()


class ClarificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_clarification_preserves_history_but_cannot_call_research_or_games(self):
        requests = []
        async def handler(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, stream=BytesStream([response_event("Uma dúvida sobre o quê?")]))
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            api = GoogleStreamingAnswers("xupon-test-project", auth=Mock(token=AsyncMock(return_value="private")),
                                         client=client)
            api.research, api.play_tv = Mock(), Mock()
            history = [dict(role="user", text="Vamos conversar sobre viagens.")]
            result = [text async for text in api.stream("uma dúvida em", history, clarify=True)]
            api.research.search.assert_not_called()
            api.play_tv.execute.assert_not_called()
        self.assertEqual(result, ["Uma dúvida sobre o quê?"])
        self.assertEqual(requests[0]["contents"][0]["parts"][0]["text"], history[0]["text"])
        self.assertEqual([f["name"] for f in requests[0]["tools"][0]["functionDeclarations"]], [RESPONSE_FUNCTION])
        self.assertEqual(requests[0]["generationConfig"]["maxOutputTokens"], 96)

    async def test_semantic_clarification_handles_unrecognized_fragment_in_one_request(self):
        requests, intents = [], []
        async def handler(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, stream=BytesStream([
                event("Um prefácio que não deve ser falado."),
                response_event("O que exatamente você quer fazer?")]))
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            api = GoogleStreamingAnswers("xupon-test-project", auth=Mock(token=AsyncMock(return_value="private")),
                                         client=client, research=Mock(), play_tv=Mock())
            result = [text async for text in api.stream("Não, o que eu quero, bem, é fazeeer...",
                                                       on_intent=intents.append)]
            api.research.search.assert_not_called()
            api.play_tv.execute.assert_not_called()
        self.assertEqual(result, ["O que exatamente você quer fazer?"])
        self.assertEqual(intents, ["clarify"])
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["toolConfig"]["functionCallingConfig"]["mode"], "ANY")

    async def test_long_or_theatrical_clarification_is_not_sent_to_voice(self):
        for text in ("Uma introdução " * 20 + "Qual informação falta?", "[laughs] O que falta?",
                     "O que falta? Como assim?", "Respire fundo e organize as ideias."):
            with self.subTest(text=text):
                intents = []
                async def handler(request):
                    return httpx.Response(200, stream=BytesStream([response_event(text)]))
                async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                    api = GoogleStreamingAnswers("xupon-test-project", auth=Mock(token=AsyncMock(return_value="private")),
                                                 client=client)
                    with self.assertRaises(AnswerError):
                        _ = [part async for part in api.stream("algo incompleto", on_intent=intents.append)]
                self.assertEqual(intents, [])


class ConversationAttentionTests(unittest.TestCase):
    def test_final_fragment_suppresses_waiting_phrase_regardless_of_endpoint(self):
        def factory(api, emit, smart_turn):
            return CommandTranscriber(api, emit, capture, listening_feedback=True)
        with tempfile.TemporaryDirectory() as folder, patch("xupon.voice_interaction.turns.pipeline.ResponseRuntime", FakeRuntime):
            c = Conversation(lambda *args, **kwargs: None, FakeHost(), FakeApi(),
                             answers=object(), voice=object(),
                             config=dict(audio_queue_chunks=4, followup_seconds=10,
                                         metrics_file=str(Path(folder) / "metrics.jsonl")),
                             transcriber_factory=factory, onset=SpeechOnset(TaggedVad()),
                             memory=ConversationMemory())
            try:
                for reason in ("semantic", "silence", "limit", "words"):
                    with self.subTest(reason=reason):
                        c.wake(c.sequence)
                        # O parcial parecia completo; só o final revela a hesitação.
                        c.transcriber.text = "Tenho uma dúvida sobre viagens."
                        c.transcriber.capture.stop(reason)
                        c.transcriber._complete("done", text="Xupon, uma dúvida em... é...")
                        self.assertTrue(c.runtime.starts[-1].clarify)
                c.wake(c.sequence)
                c.transcriber.capture.stop("semantic")
                c.transcriber._complete("done", text="Qual é a capital do Brasil?")
                self.assertFalse(c.runtime.starts[-1].clarify)
            finally:
                c.close()

    def test_attention_keeps_capture_open_and_final_clarification_uses_same_context(self):
        events, callbacks = [], []
        def factory(api, emit, smart_turn):
            return CommandTranscriber(api, emit, capture, listening_feedback=True)
        with tempfile.TemporaryDirectory() as folder, patch("xupon.voice_interaction.turns.pipeline.ResponseRuntime", FakeRuntime):
            memory = ConversationMemory()
            c = Conversation(lambda name, **fields: events.append(dict(event=name, **fields)),
                             FakeHost(), FakeApi(), answers=object(), voice=object(),
                             config=dict(audio_queue_chunks=4, followup_seconds=10,
                                         metrics_file=str(Path(folder) / "metrics.jsonl")),
                             transcriber_factory=factory, onset=SpeechOnset(TaggedVad()), memory=memory)
            self.addCleanup(c.close)
            c.runtime.attention = lambda request_id, reason, valid: callbacks.append(valid)
            c.wake(0)
            c.feed(1, VOICE * 20)
            c.feed(2, SILENCE * 32)
            revision = c.transcriber.capture.voice_revision
            c._transcription("listening_feedback", id=1, reason="pausa", revision=revision)
            self.assertTrue(callbacks[0]())
            self.assertTrue(c.busy)
            self.assertFalse(c.runtime.starts)
            self.assertFalse(memory.records)
            c.feed(3, VOICE * 4)
            self.assertFalse(callbacks[0]())
            c.transcriber.capture.stop("hesitation")
            c.transcriber._complete("done", text="Uma dúvida em")
            self.assertTrue(c.runtime.starts[0].clarify)
            session = memory.session_id
            c._publish("answer", id=1, phase="done", text="Uma dúvida sobre o quê?")
            c._publish("_response_complete", id=1, outcome="done")
            c.poll()
            self.assertIsNotNone(c.followup_deadline)
            c.wake(c.sequence, trigger="followup")
            c.transcriber._complete("done", text="Sobre aquela viagem.")
            self.assertEqual(memory.session_id, session)
            self.assertFalse(c.runtime.starts[-1].clarify)
            self.assertTrue(any(t["text"] == "Uma dúvida sobre o quê?" for t in c.runtime.starts[-1].history))


if __name__ == "__main__":
    unittest.main()
