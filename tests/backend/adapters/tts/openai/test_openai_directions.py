"""Check expressive delivery at the actual OpenAI HTTP and WebSocket boundaries."""

import base64
import json
import unittest
from threading import Event
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from xupon.adapters.tts.openai.delivery import DirectedSpeech
from xupon.bootstrap.openai_providers import voice
from xupon.bootstrap.provider_settings import ProviderSettings
from xupon.voice_interaction.speech_output.reactions import prepare_speech


class OpenAIDirectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_openai_separates_delivery_cues_from_spoken_words(self):
        """Given a whisper, a mid-sentence reset, one-shot sounds and literal brackets,
        When either OpenAI speech model renders a complete reply or fragmented text,
        Then both modes apply the directions in place and keep literal content out of instructions.

        Source: docs/guides/providers.md#openai
        """
        self.enterContext(patch.dict("os.environ", OPENAI_API_KEY="fixture-key"))
        text = (
            "Olá [sussurro] É segredo. Ainda é. [risada][normal] Use [nota]. [suspiro]"
        )
        _, tagged = prepare_speech(text)
        pcm = b"\x01\x00\x02\x00"

        async def fragments():
            for char in tagged:
                yield char

        for model in ("gpt-realtime-2.1-mini", "gpt-4o-mini-tts"):
            for streaming in (True, False):
                with self.subTest(model=model, streaming=streaming):
                    requests = []
                    service = voice(ProviderSettings(openai_tts_model=model))
                    if model.startswith("gpt-realtime"):

                        def send(raw):
                            response = json.loads(raw)["response"]
                            spoken = response["input"][0]["content"][0]["text"]
                            requests.append((spoken, response["instructions"]))

                        delta = json.dumps(
                            {
                                "type": "response.output_audio.delta",
                                "delta": base64.b64encode(pcm).decode(),
                            }
                        )
                        done = json.dumps(
                            {
                                "type": "response.done",
                                "response": {"status": "completed"},
                            }
                        )
                        socket = AsyncMock() if streaming else MagicMock()
                        socket.send.side_effect = send
                        socket.recv.side_effect = [delta, done] * 20
                        manager = MagicMock()
                        if streaming:
                            manager.__aenter__.return_value = socket
                        else:
                            manager.__enter__.return_value = socket
                        method = "connect" if streaming else "sync_connect"
                        fake = patch(
                            "xupon.adapters.tts.openai.realtime." + method,
                            return_value=manager,
                        )
                    else:

                        def respond(request):
                            body = json.loads(request.content)
                            requests.append(
                                (body["input"], body.get("instructions", ""))
                            )
                            return httpx.Response(
                                200, content=pcm, headers={"Content-Type": "audio/pcm"}
                            )

                        transport = httpx.MockTransport(respond)
                        client = httpx.AsyncClient if streaming else httpx.Client
                        fake = patch(
                            "httpx." + client.__name__,
                            return_value=client(transport=transport),
                        )

                    with fake:
                        if streaming:
                            self.assertTrue(
                                b"".join(
                                    [
                                        chunk
                                        async for chunk in service.stream(fragments())
                                    ]
                                )
                            )
                        else:
                            self.assertTrue(service.synthesize(text, Event()))
                    self.assertEqual(
                        [words for words, _ in requests],
                        ["Olá", "É segredo. Ainda é.", "Use (nota)."],
                    )
                    instructions = [item.casefold() for _, item in requests]
                    self.assertNotIn("whisper", instructions[0])
                    self.assertIn("whisper", instructions[1])
                    self.assertNotIn("whisper", instructions[2])
                    self.assertIn(
                        "before the first word, perform these cues once in order: chuckles",
                        instructions[2],
                    )
                    self.assertIn(
                        "after the last word, perform these cues once in order: sighs",
                        instructions[2],
                    )
                    self.assertNotIn("nota", "".join(instructions))

    def test_happy_preserves_phrasing_without_exposing_the_stage_label(self):
        """Given a Portuguese reply with repeated happy cues and an intentional English word,
        When the Speech and Realtime APIs receive a full reply or fragmented writer output,
        Then the repeated cue keeps a single phrase, the vocal instruction describes how to sound,
        and only the literal English word reaches the speech input.

        Source: docs/guides/providers.md#openai
        """
        text = "[happy] Que bom [feliz] ver você. [normal] A palavra é happy."
        _, prepared = prepare_speech(text)
        batch = list(DirectedSpeech().feed(prepared, final=True))
        parser = DirectedSpeech()
        streamed = [part for char in prepared for part in parser.feed(char)]
        streamed.extend(parser.feed("", final=True))
        self.assertEqual(batch, streamed)
        self.assertEqual(
            [p.text for p in batch], ["Que bom ver você.", "A palavra é happy."]
        )
        self.assertIn("smile", batch[0].instructions.lower())
        self.assertNotIn("happy", batch[0].instructions.lower())
        self.assertNotIn("smile", batch[1].instructions.lower())

    def test_stream_releases_first_sentence_and_keeps_following_phrases_connected(self):
        """Given several short sentences with the same delivery,
        When the writer is still streaming,
        Then the listener can hear the first sentence early and subsequent words keep their phrasing.

        Source: docs/guides/providers.md#openai
        """
        parser = DirectedSpeech()
        first = list(parser.feed("[happy] Bom dia! Que"))
        self.assertEqual([p.text for p in first], ["Bom dia!"])
        self.assertEqual(list(parser.feed(" bom. Pode entrar.")), [])
        self.assertEqual(
            [p.text for p in parser.feed("", final=True)], ["Que bom. Pode entrar."]
        )
        self.assertEqual(
            [
                p.text
                for p in DirectedSpeech().feed(
                    "[happy] Bom dia! Que bom. Pode entrar.", final=True
                )
            ],
            ["Bom dia! Que bom. Pode entrar."],
        )

    def test_cues_survive_fragmentation_and_segment_limits(self):
        """Given a gesture before a long whispered passage and an unknown bracketed phrase,
        When the text arrives one character at a time or all at once,
        Then the bounded passages retain their wording and style and consume each gesture once.

        Source: docs/guides/providers.md#openai
        """
        text = (
            "[whispers][laughs](quietly) " + "phrase " * 100 + "[unknown cue]. [sighs]"
        )
        whole = list(DirectedSpeech().feed(text, final=True))
        parser = DirectedSpeech()
        streamed = [item for char in text for item in parser.feed(char)]
        streamed.extend(parser.feed("", final=True))
        self.assertEqual(whole, streamed)
        self.assertGreater(len(streamed), 1)
        self.assertTrue(
            all(
                len(p.text) <= 400 and "whisper" in p.instructions.lower()
                for p in streamed
            )
        )
        self.assertEqual(sum("laughing" in p.instructions for p in streamed), 1)
        self.assertIn("sighs", streamed[-1].instructions)
        self.assertIn("(quietly)", streamed[0].text)
        self.assertIn("(unknown cue)", streamed[-1].text)
        self.assertTrue(all("unknown cue" not in p.instructions for p in streamed))
