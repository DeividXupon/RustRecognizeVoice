import asyncio
import base64
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
from websockets.datastructures import Headers
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response

from xupon.conversation.ports import AnswerError
from xupon.adapters.tts.elevenlabs.streaming import ElevenStreamingVoice
from xupon.adapters.llm.gemini.streaming import GoogleStreamingAnswers, sse_data
from xupon.voice_interaction.speech_output.ports import VoiceError
from xupon.adapters.tts.elevenlabs.voice import load_voice_config


async def fragments(items):
    for item in items:
        yield item


class BytesStream(httpx.AsyncByteStream):
    def __init__(self, chunks, gate=None):
        self.chunks, self.gate = chunks, gate
        self.closed = False
        self.waiting = asyncio.Event()

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk
        if self.gate:
            self.waiting.set()
            await self.gate.wait()

    async def aclose(self):
        self.closed = True


def event(text=None, finish=None, **extra):
    candidate = {"content": {"parts": [{"text": text}] if text else []}}
    if finish:
        candidate["finishReason"] = finish
    return ("data: " + json.dumps({"candidates": [candidate], **extra}, ensure_ascii=False) + "\r\n\r\n").encode()


class GeminiTests(unittest.IsolatedAsyncioTestCase):
    async def test_sse_utf8_crlf_multiline_comments_and_eof_are_incremental(self):
        raw = ': keepalive\r\ndata: {"text":\r\ndata: "ação"}\r\n\r\ndata: fim'.encode()
        result = [item async for item in sse_data(fragments(bytes([byte]) for byte in raw))]
        self.assertEqual(result, ['{"text":\n"ação"}', 'fim'])

    async def test_stream_preserves_history_tags_usage_and_ignores_thoughts(self):
        requests = []
        body = event('[encantado] Olá ') + event('ação.', 'STOP', usageMetadata={'totalTokenCount': 12, 'secret': 'never'})
        stream = BytesStream([body[i:i + 1] for i in range(len(body))])
        async def handler(request):
            requests.append(request)
            return httpx.Response(200, stream=stream)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            api = GoogleStreamingAnswers('xupon-test-project', auth=Mock(token=AsyncMock(return_value='private')), client=client)
            history = [{'role': 'user', 'text': 'Olá'}, {'role': 'model', 'text': 'Oi.'}]
            chunks = [item async for item in api.stream('Continue.', history)]
        self.assertEqual(chunks, ['[encantado] Olá ', 'ação.'])
        self.assertEqual(api.last_usage, {'totalTokenCount': 12})
        self.assertEqual(api.last_finish_reason, 'STOP')
        self.assertTrue(stream.closed)
        self.assertIn('streamGenerateContent?alt=sse', str(requests[0].url))
        contents = json.loads(requests[0].content)['contents']
        self.assertEqual([x['role'] for x in contents], ['user', 'model', 'user'])
        self.assertEqual(contents[-1]['parts'][0]['text'], 'Continue.')

    async def test_failure_before_decision_does_not_publish_provisional_text_or_retry(self):
        for tail in (b'', b'data: {broken}\n\n', event(None, 'SAFETY')):
            calls = []
            async def handler(request):
                calls.append(request)
                return httpx.Response(200, stream=BytesStream([event('Parte. '), tail]))
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                api = GoogleStreamingAnswers('xupon-test-project', auth=Mock(token=AsyncMock(return_value='private')), client=client)
                generator = api.stream('Pergunta.')
                with self.assertRaises(AnswerError):
                    await anext(generator)
            self.assertEqual(len(calls), 1)

    async def test_cancel_closes_http_while_read_is_waiting(self):
        body = BytesStream([event('Começou.')], asyncio.Event())
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=body))) as client:
            api = GoogleStreamingAnswers('xupon-test-project', auth=Mock(token=AsyncMock(return_value='private')), client=client)
            generator = api.stream('Pergunta.')
            task = asyncio.create_task(anext(generator))
            await asyncio.wait_for(body.waiting.wait(), 1)
            self.assertFalse(task.done())
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(body.closed)

    async def test_http_error_bodies_are_not_logged_or_exposed(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(403, text='private-token'))) as client:
            api = GoogleStreamingAnswers('xupon-test-project', auth=Mock(token=AsyncMock(return_value='private-token')), client=client)
            with self.assertRaises(AnswerError) as error:
                _ = [item async for item in api.stream('Pergunta.')]
            self.assertNotIn('private-token', str(error.exception))


class FakeSocket:
    def __init__(self, early=False, fail_after_audio=False):
        self.sent = []
        self.incoming = asyncio.Queue()
        self.closed = False
        self.early = early
        self.fail_after_audio = fail_after_audio
        self.sent_audio = False

    async def send(self, message):
        data = json.loads(message)
        self.sent.append(data)
        if (data.get('inputs') and self.early and not self.sent_audio) or data.get('close_socket') and not self.sent_audio:
            self.sent_audio = True
            await self.incoming.put(json.dumps({'audio': base64.b64encode(b'\x01\x00\x02').decode()}))
            await self.incoming.put(json.dumps({'audio': base64.b64encode(b'\x00').decode()}))
            if self.fail_after_audio:
                await self.incoming.put(json.dumps({'error': 'private detail', 'code': 'unsupported_model'}))
        if data.get('close_socket') and not self.fail_after_audio:
            await self.incoming.put(json.dumps({'is_final': True}))

    async def recv(self):
        return await self.incoming.get()

    async def close(self):
        self.closed = True


class ElevenTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.key = patch('xupon.adapters.tts.elevenlabs.streaming.load_api_key', return_value='private-key')
        self.key.start()
        self.addCleanup(self.key.stop)

    async def test_dialogue_alignment_marks_mid_reply_eye_change_in_playback_seconds(self):
        from xupon.voice_interaction.speech_output.reactions import ExpressionTrack
        socket = FakeSocket()
        socket.sent_audio = True
        audio = base64.b64encode(bytes(24000)).decode()  # Meio segundo por pacote.
        for token, ms in [("[sad]Oi", 0), ("[happy]sim", 150)]:
            await socket.incoming.put(json.dumps({"audio": audio, "alignment": {
                "chars": [token], "char_start_times_ms": [ms]}}))
        connector = AsyncMock(return_value=socket)
        provider = ElevenStreamingVoice(ws_connect=connector)
        self.addAsyncCleanup(provider.aclose)
        track = ExpressionTrack("[sad]Oi[happy]sim")
        chunks = [c async for c in provider.stream(fragments(["[sad]Oi[happy]sim"]), expressions=track)]
        self.assertEqual(sum(map(len, chunks)), 48000)
        self.assertIn("sync_alignment=true", connector.call_args.args[0])
        self.assertEqual([track.at(t) for t in (0, .60, .66)], ["sad", "sad", "happy"])

    async def test_v4_dialogue_keeps_voice_native_tags_and_even_pcm_without_waiting_for_text_end(self):
        socket = FakeSocket(early=True)
        connector = AsyncMock(return_value=socket)
        provider = ElevenStreamingVoice(ws_connect=connector)
        gate = asyncio.Event()
        async def text():
            yield '[proud, grandiose, projecting with rising emphasis]'
            yield ' Minha genialidade '
            await gate.wait()
            yield 'está pronta.'
        generator = provider.stream(text())
        try:
            self.assertEqual(await asyncio.wait_for(anext(generator), 1), b'\x01\x00')
            self.assertFalse(gate.is_set())
            gate.set()
            rest = [chunk async for chunk in generator]
            self.assertEqual(b''.join(rest), b'\x02\x00')
            url = connector.call_args.args[0]
            self.assertIn('/text-to-dialogue/stream-input?', url)
            self.assertIn('model_id=eleven_v4', url)
            self.assertIn('output_format=pcm_24000', url)
            self.assertEqual(socket.sent[0]['voices'], [load_voice_config()['voice_id']])
            sent_text = [entry['text'] for data in socket.sent for entry in data.get('inputs', [])]
            self.assertTrue(all(value.count('[') == value.count(']') for value in sent_text))
            self.assertEqual(''.join(sent_text).count(load_voice_config()['base_direction']), 1)
            self.assertTrue(socket.closed)
        finally:
            gate.set()
            await generator.aclose()
            await provider.aclose()

    async def test_cancel_closes_transport_and_never_flushes_pending_text(self):
        socket = FakeSocket(early=True)
        provider = ElevenStreamingVoice(ws_connect=AsyncMock(return_value=socket))
        input_closed = asyncio.Event()
        async def text():
            try:
                yield 'Esta frase está sendo falada. '
                await asyncio.Event().wait()
            finally:
                input_closed.set()
        generator = provider.stream(text())
        try:
            await anext(generator)
            await anext(generator)
            task = asyncio.create_task(anext(generator))
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(socket.closed)
            self.assertTrue(input_closed.is_set())
            self.assertFalse(any(data.get('flush') or data.get('close_socket') for data in socket.sent))
        finally:
            await generator.aclose()
            await provider.aclose()

    async def test_consumer_aclose_at_yield_releases_websocket_and_source(self):
        socket = FakeSocket(early=True)
        provider = ElevenStreamingVoice(ws_connect=AsyncMock(return_value=socket))
        async def text():
            yield 'Texto parcial. '
            await asyncio.Event().wait()
        generator = provider.stream(text())
        await anext(generator)
        await generator.aclose()
        self.assertTrue(socket.closed)
        self.assertFalse(any(data.get('close_socket') for data in socket.sent))
        await provider.aclose()

    async def test_unsupported_handshake_falls_back_to_http_sentences_same_voice_and_stitching(self):
        connector = AsyncMock(side_effect=InvalidStatus(Response(404, 'Not found', Headers(), b'private-error')))
        calls = []
        async def handler(request):
            calls.append(request)
            return httpx.Response(200, headers={'request-id': f'request-{len(calls)}'}, stream=BytesStream([b'\x01', b'\x00']))
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = ElevenStreamingVoice(ws_connect=connector, client=client)
            audio = b''.join([chunk async for chunk in provider.stream(fragments(['Primeira frase. ', 'Segunda frase.']))])
        self.assertEqual(audio, b'\x01\x00' * 2)
        self.assertEqual(provider.transport_used, 'http')
        self.assertEqual(len(calls), 2)
        self.assertEqual(json.loads(calls[1].content)['previous_request_ids'], ['request-1'])
        self.assertTrue(all(json.loads(call.content)['model_id'] == 'eleven_v4' for call in calls))
        self.assertTrue(all('/text-to-speech/' + load_voice_config()['voice_id'] + '/stream' in str(call.url) for call in calls))

    async def test_no_fallback_or_retry_after_any_audio(self):
        socket = FakeSocket(early=True, fail_after_audio=True)
        calls = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: calls.append(request))) as client:
            provider = ElevenStreamingVoice(ws_connect=AsyncMock(return_value=socket), client=client)
            generator = provider.stream(fragments(['Texto completo. ']))
            await anext(generator)
            await anext(generator)
            with self.assertRaises(VoiceError) as error:
                await anext(generator)
            self.assertNotIn('private detail', str(error.exception))
        self.assertFalse(calls)
        self.assertTrue(socket.closed)

    async def test_numeric_text_rejected_by_ttd_uses_http_once_without_changing_words(self):
        socket = FakeSocket()
        async def reject_numeric(message):
            data = json.loads(message)
            socket.sent.append(data)
            if data.get('inputs'):
                await socket.incoming.put(json.dumps({'code': 1008, 'error': 'input_text_empty', 'message': 'private detail'}))
        socket.send = reject_numeric
        calls = []
        async def handler(request):
            calls.append(request)
            return httpx.Response(200, stream=BytesStream([b'\x01\x00']))
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = ElevenStreamingVoice(ws_connect=AsyncMock(return_value=socket), client=client)
            audio = [item async for item in provider.stream(fragments(['5.']))]
        self.assertEqual(audio, [b'\x01\x00'])
        self.assertEqual(len(calls), 1)
        self.assertTrue(json.loads(calls[0].content)['text'].endswith('5.'))
        self.assertEqual(provider.transport_used, 'http')
        self.assertIn('resposta curta', provider.fallback_reason)


if __name__ == '__main__':
    unittest.main()
