import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from xupon.voice_interaction.speech_input.transcription import CommandCapture, CommandTranscriber, SileroVad, VAD_FRAME_BYTES
from xupon.adapters.stt.google.recognizer import GoogleSpeech, SpeechStream, Transcript, cloud_error

SILENCE = bytes(VAD_FRAME_BYTES)
VOICE = b'\x01\x00' * (VAD_FRAME_BYTES // 2)
NOISE = b'\x02\x00' * (VAD_FRAME_BYTES // 2)


class TaggedVad:
    def reset(self):
        pass

    def probability(self, frame):
        return {SILENCE: 0.0, VOICE: 0.95, NOISE: 0.7}[frame]


def capture():
    return CommandCapture(TaggedVad())


class CaptureTests(unittest.TestCase):
    def test_silence_and_short_click_do_not_restart_the_timer(self):
        command = capture()
        command.feed(VOICE * 6 + SILENCE * 10)
        command.feed(VOICE)  # Um estalo de 32 ms, não uma nova palavra.
        command.feed(SILENCE * 21)
        self.assertTrue(command.done)
        self.assertEqual(command.reason, 'silence')
        self.assertEqual(command.silence_ms, 1024)
        self.assertEqual(command.last_voice_ms, 192)
        before = bytes(command.audio)
        self.assertEqual(command.feed(VOICE), b'')
        self.assertEqual(bytes(command.audio), before)

    def test_new_word_at_the_boundary_has_time_to_be_confirmed(self):
        command = capture()
        command.feed(VOICE * 6 + SILENCE * 31)
        self.assertEqual(command.silence_ms, 992)
        command.feed(VOICE)
        self.assertFalse(command.done)
        command.feed(VOICE * 2)
        self.assertEqual(command.silence_ms, 0)
        command.feed(SILENCE * 31)
        self.assertFalse(command.done)
        command.feed(SILENCE)
        self.assertTrue(command.done)

    def test_initial_silence_and_continuous_speech_have_limits(self):
        command = capture()
        command.feed(SILENCE * 15)
        self.assertFalse(command.done)
        command.feed(SILENCE)
        self.assertFalse(command.done)  # Há tempo para começar a falar após o verde.
        command.feed(SILENCE * 31)
        self.assertFalse(command.done)  # A antiga janela de 1,5 s não encerra mais.
        command.feed(SILENCE * 109)
        self.assertFalse(command.done)
        self.assertEqual(command.elapsed_ms, 4992)
        command.feed(SILENCE)
        self.assertTrue(command.done)
        self.assertFalse(command.has_voice)
        self.assertEqual(command.elapsed_ms, 5024)
        command = capture()
        command.feed(VOICE * 1000)
        self.assertTrue(command.done)
        self.assertEqual(command.elapsed_ms, 30000)
        self.assertEqual(len(command.audio), 16000 * 2 * 30)
        self.assertEqual(command.reason, 'limit')

    def test_silero_handles_silence_fan_noise_and_reset_without_modifying_pcm(self):
        import numpy as np
        vad = SileroVad()
        rng = np.random.default_rng(7)
        t = np.arange(96000) / 16000
        fan = 0.03 * np.sin(2 * np.pi * 120 * t) + rng.normal(0, 0.008, len(t))
        for samples in (np.zeros(96000), fan, np.zeros(96000)):
            command = CommandCapture(vad)
            pcm = (samples * 32767).astype('<i2').tobytes()
            for offset in range(0, len(pcm), 2560):
                command.feed(pcm[offset:offset + 2560])
                if command.done:
                    break
            self.assertTrue(command.done)
            self.assertFalse(command.has_voice)
            self.assertEqual(bytes(command.audio), pcm[:len(command.audio)])
            self.assertGreaterEqual(command.elapsed_ms, 5000)
            self.assertLess(command.elapsed_ms, 5100)


class FakeStream:
    def __init__(self, callback):
        self.callback = callback
        self.audio = bytearray()
        self.finished = self.cancelled = False

    def send(self, pcm):
        self.audio.extend(pcm)

    def finish(self):
        self.finished = True

    def cancel(self):
        self.cancelled = True


class FakeApi:
    def __init__(self):
        self.streams = []

    def open_stream(self, callback):
        stream = FakeStream(callback)
        self.streams.append(stream)
        return stream


class FlowTests(unittest.TestCase):
    def test_identification_gets_finished_voice_once_without_initial_wait_or_long_tail(self):
        worker, api, events, clock = self.make_transcriber()
        clips = []
        worker.audio_ready = lambda request_id, pcm: clips.append((request_id, pcm))
        worker.start(1, 0)
        worker.feed(1, SILENCE * 100)
        worker.feed(2, VOICE * 20)
        self.assertFalse(clips)
        worker.feed(3, SILENCE * 32)
        self.assertEqual(clips, [(1, SILENCE * 10 + VOICE * 20 + SILENCE * 5)])
        self.assertTrue(api.streams[0].finished)
        api.streams[0].callback({'kind': 'done', 'text': 'Uma pergunta'})
        worker.poll()
        self.assertEqual(len(clips), 1)
        self.assertEqual(events[-1]['phase'], 'done')

    def test_identification_does_not_receive_silence_or_disconnected_partial_voice(self):
        worker, api, events, clock = self.make_transcriber()
        clips = []
        worker.audio_ready = lambda request_id, pcm: clips.append((request_id, pcm))
        worker.start(1, 0)
        worker.feed(1, SILENCE * 157)
        self.assertFalse(clips)
        worker.start(2, 1)
        worker.feed(2, VOICE * 20)
        worker.input_lost()
        self.assertFalse(clips)

    def test_identification_callback_failure_does_not_abort_google_transcription(self):
        worker, api, events, clock = self.make_transcriber()
        def broken_callback(request_id, pcm):
            raise RuntimeError('conteúdo interno que não deve aparecer')
        worker.audio_ready = broken_callback
        worker.start(1, 0)
        worker.feed(1, VOICE * 20 + SILENCE * 32)
        self.assertTrue(api.streams[0].finished)
        failure = next(e for e in events if e['event'] == 'speaker')
        self.assertEqual(failure['phase'], 'error')
        self.assertNotIn('conteúdo interno', failure['message'])
        api.streams[0].callback({'kind': 'done', 'text': 'Texto preservado'})
        worker.poll()
        self.assertEqual(events[-1]['text'], 'Texto preservado')
        self.assertEqual(events[-1]['phase'], 'done')

    def test_legacy_early_final_still_delivers_voice_for_identification(self):
        worker, api, events, clock = self.make_transcriber()
        clips = []
        worker.audio_ready = lambda request_id, pcm: clips.append((request_id, pcm))
        worker.start(1, 0)
        worker.feed(1, VOICE * 20)
        api.streams[0].callback({'kind': 'done', 'text': 'Uma pergunta'})
        worker.poll()
        self.assertEqual(clips, [(1, VOICE * 20)])

    def test_input_loss_discards_incomplete_command_and_history_and_ignores_late_cloud_result(self):
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 6)
        stream = api.streams[0]
        stream.callback({'kind': 'partial', 'text': 'Acenda a'})
        worker.poll()
        worker.input_lost()
        self.assertTrue(stream.cancelled)
        self.assertFalse(worker.busy)
        self.assertFalse(worker.history)
        self.assertEqual(events[-1]['phase'], 'error')
        self.assertIn('desconectou', events[-1]['message'])
        stream.callback({'kind': 'done', 'text': 'Acenda a luz'})
        worker.poll()
        self.assertEqual(events[-1]['phase'], 'error')
        worker.feed(2, SILENCE)
        self.assertTrue(worker.start(2, 2))
        self.assertEqual(len(api.streams), 1)
        worker.close()

    def make_transcriber(self):
        api, events, clock = FakeApi(), [], [0.0]
        transcriber = CommandTranscriber(api, lambda event, **fields: events.append(dict(event=event, **fields)),
                                        capture, clock=lambda: clock[0])
        return transcriber, api, events, clock

    @staticmethod
    def beeps(events):
        return [event for event in events if event['event'] == 'waiting_beep']

    def test_silence_beeps_at_half_time_without_changing_capture_or_deadline(self):
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 6)
        api.streams[0].callback({'kind': 'streaming'})
        worker.poll()
        deadline = worker.progress_deadline
        clock[0] = 0.480
        worker.feed(2, SILENCE * 15)
        self.assertFalse(self.beeps(events))
        clock[0] = 0.512
        worker.feed(3, SILENCE)
        self.assertEqual(len(self.beeps(events)), 1)
        self.assertEqual(self.beeps(events)[0]['id'], 1)
        self.assertEqual(self.beeps(events)[0]['reason'], 'Pausa sem fala · 512ms')
        self.assertEqual(worker.capture.silence_ms, 512)
        self.assertEqual(worker.progress_deadline, deadline)
        self.assertFalse(worker.capture.done)
        self.assertFalse(api.streams[0].finished)
        worker.poll()
        self.assertEqual(len(self.beeps(events)), 1)

    def test_text_warning_at_one_second_and_no_beep_when_capture_ends(self):
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 6)
        api.streams[0].callback({'kind': 'streaming'})
        worker.poll()
        clock[0] = 0.999
        worker.poll()
        self.assertFalse(self.beeps(events))
        clock[0] = 1
        worker.poll()
        self.assertEqual(len(self.beeps(events)), 1)
        self.assertEqual(self.beeps(events)[0]['reason'], 'Sem texto novo · 1000ms')
        clock[0] = 2
        worker.poll()
        self.assertTrue(worker.capture.done)
        clock[0] = 4
        worker.poll()
        self.assertEqual(len(self.beeps(events)), 1)

    def test_both_midpoints_at_once_produce_only_one_beep(self):
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 6)
        api.streams[0].callback({'kind': 'streaming'})
        worker.poll()
        clock[0] = 1
        worker.feed(2, SILENCE * 16)
        worker.poll()
        self.assertEqual(len(self.beeps(events)), 1)
        self.assertEqual(self.beeps(events)[0]['reason'], 'Sem fala/texto: 512/1000ms')

    def test_silence_then_unrecognized_voice_suppresses_second_beep_and_rearms_after_3500_ms(self):
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 6)
        stream = api.streams[0]
        stream.callback({'kind': 'streaming'})
        worker.poll()
        clock[0] = 0.512
        worker.feed(2, SILENCE * 16)
        first_beep = clock[0]
        self.assertEqual(len(self.beeps(events)), 1)
        clock[0] = 0.6
        worker.feed(3, VOICE * 3)  # Som voltou, mas não produziu palavras.
        clock[0] = 1
        worker.poll()  # Metade do prazo do texto: não pode tocar de novo.
        self.assertEqual(len(self.beeps(events)), 1)
        clock[0] = 1.5
        stream.callback({'kind': 'partial', 'text': 'Acenda'})
        worker.poll()
        clock[0] = 3
        stream.callback({'kind': 'partial', 'text': 'Acenda a luz'})
        worker.poll()
        clock[0] = first_beep + 3.499
        worker.feed(4, SILENCE * 16)
        self.assertEqual(len(self.beeps(events)), 1)
        clock[0] = first_beep + 3.5
        worker.poll()
        self.assertEqual(len(self.beeps(events)), 2)
        self.assertFalse(worker.capture.done)

    def test_beep_cooldown_survives_activation_change_and_does_not_queue_old_warnings(self):
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 6)
        clock[0] = 0.512
        worker.feed(2, SILENCE * 16)
        self.assertEqual(len(self.beeps(events)), 1)
        worker.close()
        worker.start(2, 2)
        clock[0] = 0.6
        worker.feed(3, VOICE * 3)
        clock[0] = 1.2
        worker.feed(4, SILENCE * 16)
        self.assertEqual(len(self.beeps(events)), 1)
        worker.feed(5, VOICE * 3)
        clock[0] = 5
        worker.poll()  # Aviso antigo não fica enfileirado depois que a pausa acaba.
        self.assertEqual(len(self.beeps(events)), 1)
        worker.feed(6, SILENCE * 16)
        self.assertEqual(len(self.beeps(events)), 2)
        self.assertEqual(self.beeps(events)[-1]['id'], 2)

    def test_idle_stream_ends_at_two_seconds_even_before_first_text_or_during_strong_voice(self):
        for initial_text in ('', 'Acenda a luz'):
            with self.subTest(initial_text=initial_text):
                worker, api, events, clock = self.make_transcriber()
                worker.start(1, 0)
                worker.feed(1, VOICE * 6)
                stream = api.streams[0]
                clock[0] = 4  # Login/conexão ainda pendentes não iniciam o prazo.
                worker.poll()
                self.assertFalse(worker.capture.done)
                stream.callback({'kind': 'streaming'})
                if initial_text:
                    stream.callback({'kind': 'partial', 'text': initial_text})
                worker.poll()
                clock[0] = 5.999
                worker.feed(2, VOICE * 10)
                worker.poll()
                self.assertFalse(worker.capture.done)
                clock[0] = 6
                worker.poll()
                self.assertTrue(worker.capture.done)
                self.assertEqual(worker.capture.reason, 'words')
                self.assertEqual(worker.capture.silence_ms, 0)
                self.assertTrue(stream.finished)
                self.assertFalse(stream.cancelled)
                self.assertEqual(events[-1]['phase'], 'transcribing')
                self.assertIn('2 s', events[-1]['message'])
                sent = bytes(stream.audio)
                worker.feed(3, VOICE * 5)
                self.assertEqual(bytes(stream.audio), sent)
                # Fecha o envio; continua recebendo o resultado final.
                stream.callback({'kind': 'done', 'text': 'Acenda a luz.'})
                worker.poll()
                self.assertFalse(worker.busy)
                self.assertEqual(events[-1]['text'], 'Acenda a luz.')

    def test_duplicate_empty_and_punctuation_only_results_do_not_extend_stream(self):
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, NOISE * 6)
        stream = api.streams[0]
        stream.callback({'kind': 'streaming'})
        stream.callback({'kind': 'partial', 'text': 'Acenda a luz'})
        worker.poll()
        for timestamp, text in [(0.2, 'Acenda a luz'), (0.5, ''), (1.9, 'ACENDA A LUZ.')]:
            clock[0] = timestamp
            stream.callback({'kind': 'partial', 'text': text,
                             'word_end_ms': 9999, 'result_end_ms': 9999})
            worker.poll()
            self.assertFalse(worker.capture.done)
        clock[0] = 2
        worker.poll()
        self.assertTrue(worker.capture.done)
        self.assertEqual(worker.capture.reason, 'words')

    def test_new_words_restart_two_seconds_but_late_results_cannot_reopen_capture(self):
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 6)
        stream = api.streams[0]
        stream.callback({'kind': 'streaming'})
        stream.callback({'kind': 'partial', 'text': 'Acenda'})
        worker.poll()
        clock[0] = 0.75
        stream.callback({'kind': 'partial', 'text': 'Acenda a luz'})
        worker.poll()
        clock[0] = 2.749
        worker.poll()
        self.assertFalse(worker.capture.done)
        clock[0] = 2.75
        worker.poll()
        self.assertTrue(worker.capture.done)
        deadline = worker.deadline
        clock[0] = 3
        stream.callback({'kind': 'partial', 'text': 'Acenda a luz da sala'})
        stream.callback({'kind': 'streaming'})
        worker.poll()
        self.assertEqual(worker.deadline, deadline)
        self.assertIsNone(worker.progress_deadline)
        self.assertEqual(events[-1]['phase'], 'transcribing')
        stream.callback({'kind': 'done', 'text': 'Acenda a luz da sala.'})
        worker.poll()
        self.assertEqual(events[-1]['text'], 'Acenda a luz da sala.')
        self.assertTrue(worker.start(2, worker.last_sequence))
        self.assertIsNone(worker.progress_deadline)
        self.assertEqual(worker.words, ())

    def test_streams_before_the_end_but_only_after_activation_and_confirmation(self):
        worker, api, events, _ = self.make_transcriber()
        worker.feed(1, SILENCE * 3)
        worker.feed(2, VOICE)
        worker.start(1, after_frame=1)
        self.assertFalse(api.streams)
        worker.feed(3, VOICE * 2)
        stream = api.streams[0]
        self.assertEqual(stream.audio, VOICE * 3)
        self.assertFalse(stream.finished)
        stream.callback({'kind': 'partial', 'text': 'Acenda a luz',
                         'word_end_ms': 96, 'result_end_ms': 96})
        worker.poll()
        self.assertEqual(events[-1]['text'], 'Acenda a luz')
        self.assertEqual(events[-1]['phase'], 'capturing')
        worker.feed(4, SILENCE * 32)
        self.assertTrue(stream.finished)
        self.assertTrue(worker.busy)
        stream.callback({'kind': 'done', 'text': 'Acenda a luz.'})
        worker.poll()
        self.assertFalse(worker.busy)
        self.assertEqual(events[-1]['text'], 'Acenda a luz.')
        self.assertEqual(events[-1]['phase'], 'done')
        self.assertTrue(stream.cancelled)

    def test_silent_activation_and_isolated_click_never_open_cloud_stream(self):
        worker, api, events, _ = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, SILENCE * 10 + VOICE + SILENCE * 36)
        self.assertTrue(worker.busy)
        self.assertFalse(api.streams)
        worker.feed(2, SILENCE * 110)
        self.assertFalse(worker.busy)
        self.assertFalse(api.streams)
        self.assertEqual(events[-1]['phase'], 'done')

    def test_late_first_word_survives_five_second_boundary_with_bounded_preroll(self):
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, SILENCE * 156)
        clock[0] = 4.992
        worker.poll()
        self.assertTrue(worker.busy)
        self.assertFalse(worker.capture.done)
        self.assertIsNone(worker.progress_deadline)
        self.assertFalse(api.streams)
        self.assertFalse(self.beeps(events))
        worker.feed(2, VOICE)  # Primeiro fonema junto ao limite ainda pode ser confirmado.
        self.assertFalse(worker.capture.done)
        self.assertFalse(api.streams)
        worker.feed(3, VOICE * 2)
        self.assertEqual(worker.capture.first_voice_ms, 4992)
        stream = api.streams[0]
        self.assertEqual(stream.audio, SILENCE * 10 + VOICE * 3)
        self.assertLess(len(stream.audio), 16000 * 2)  # Cabe na fila de rede de 4 s.
        self.assertFalse(worker.capture.done)
        stream.callback({'kind': 'streaming'})
        worker.poll()
        self.assertEqual(worker.progress_deadline, clock[0] + 2)
        worker.feed(4, SILENCE * 31)
        self.assertFalse(stream.finished)
        worker.feed(5, SILENCE)
        self.assertTrue(stream.finished)  # A pausa após fala continua em 1 s.
        stream.callback({'kind': 'done', 'text': 'Acenda a luz.'})
        worker.poll()
        self.assertEqual(events[-1]['text'], 'Acenda a luz.')
        self.assertFalse(worker.busy)

    def test_server_timeout_stops_capture_and_still_accepts_final_results(self):
        worker, api, events, _ = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 5)
        stream = api.streams[0]
        stream.callback({'kind': 'endpoint'})
        worker.poll()
        self.assertTrue(worker.capture.done)
        self.assertEqual(events[-1]['phase'], 'transcribing')
        sent = bytes(stream.audio)
        worker.feed(2, VOICE * 5)
        self.assertEqual(bytes(stream.audio), sent)
        stream.callback({'kind': 'done', 'text': 'Luz.'})
        worker.poll()
        self.assertEqual(events[-1]['text'], 'Luz.')

    def test_final_response_timeout_releases_activation_and_ignores_old_callbacks(self):
        worker, api, events, clock = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 5 + SILENCE * 32)
        old = api.streams[0]
        self.assertFalse(worker.start(2, 1))
        worker.feed(2, SILENCE)
        clock[0] = 11
        worker.poll()
        self.assertFalse(worker.busy)
        self.assertEqual(events[-1]['phase'], 'error')
        self.assertTrue(old.cancelled)
        self.assertTrue(worker.start(2, 2))
        old.callback({'kind': 'done', 'text': 'Resposta antiga'})
        worker.poll()
        self.assertEqual(worker.request_id, 2)
        self.assertEqual(events[-1]['text'], '')

    def test_backpressure_becomes_visible_error_and_next_activation_works(self):
        worker, api, events, _ = self.make_transcriber()
        worker.start(1, 0)
        worker.feed(1, VOICE * 3)
        api.streams[0].send = Mock(side_effect=RuntimeError('A conexão não acompanhou o áudio.'))
        worker.feed(2, VOICE * 3)
        self.assertFalse(worker.busy)
        self.assertEqual(events[-1]['phase'], 'error')
        self.assertTrue(api.streams[0].cancelled)
        self.assertTrue(worker.start(2, 2))

    def test_stale_activation_and_shutdown_never_upload_other_audio(self):
        worker, api, events, _ = self.make_transcriber()
        for sequence in range(1, 60):
            worker.feed(sequence, SILENCE)
        self.assertFalse(worker.start(1, 1))
        self.assertEqual(events[-1]['phase'], 'error')
        self.assertFalse(api.streams)
        worker.start(2, 59)
        worker.feed(60, VOICE * 3)
        worker.close()
        self.assertFalse(worker.busy)
        self.assertTrue(api.streams[0].cancelled)


class CloudTests(unittest.TestCase):
    @patch('xupon.adapters.stt.google.recognizer.gcloud', side_effect=['startup-token', 'first-token', 'renewed-token'])
    @patch('google.cloud.speech_v1.SpeechClient')
    def test_each_session_obtains_current_credentials_without_assuming_token_lifetime(self, client, auth):
        api = GoogleSpeech('xupon-test-project')
        api.client()
        api.client()
        credentials = [call.kwargs['credentials'] for call in client.call_args_list]
        self.assertEqual([credential.token for credential in credentials], ['first-token', 'renewed-token'])
        self.assertTrue(all(c.quota_project_id == api.project for c in credentials))

    @patch('xupon.adapters.stt.google.recognizer.gcloud', return_value='test-token')
    def test_config_uses_streaming_events_word_times_and_portuguese(self, auth):
        api = GoogleSpeech('xupon-test-project')
        config = api.config()
        self.assertTrue(config.interim_results)
        self.assertTrue(config.enable_voice_activity_events)
        self.assertTrue(config.config.enable_word_time_offsets)
        self.assertEqual(config.config.sample_rate_hertz, 16000)
        self.assertEqual(config.config.language_code, 'pt-BR')
        self.assertEqual(config.voice_activity_timeout.speech_end_timeout.total_seconds(), 1.0)
        timeout = type(config).pb(config).voice_activity_timeout.speech_end_timeout
        self.assertEqual((timeout.seconds, timeout.nanos), (1, 0))
        self.assertFalse(config.single_utterance)

    def test_final_segments_interim_revisions_and_repeated_words_do_not_duplicate_text(self):
        from google.cloud import speech_v1 as speech

        def result(text, seconds, final=False):
            return speech.StreamingRecognitionResult(
                alternatives=[{'transcript': text, 'words': [{'word': text, 'end_time': {'seconds': seconds}}]}],
                result_end_time={'seconds': seconds}, is_final=final)

        transcript = Transcript()
        transcript.update([result('Acenda', 1)])
        transcript.update([result('Acenda a luz.', 2, True), result('da', 3)])
        self.assertEqual(transcript.text, 'Acenda a luz. da')
        transcript.update([result('Acenda a luz.', 2, True), result('da sala.', 4, True)])
        self.assertEqual(transcript.text, 'Acenda a luz. da sala.')
        transcript.update([result('Luz.', 5, True)])
        self.assertEqual(transcript.text, 'Acenda a luz. da sala. Luz.')
        self.assertEqual(transcript.word_end_ms, 5000)

    def test_grpc_failures_do_not_expose_credentials(self):
        from google.api_core import exceptions
        error = cloud_error(exceptions.PermissionDenied('Bearer secret-token'))
        self.assertIn('faturamento', error)
        self.assertNotIn('secret-token', error)

    def test_network_wait_does_not_block_microphone_and_queue_is_bounded(self):
        entered, release = threading.Event(), threading.Event()
        api = Mock()

        def slow_client():
            entered.set()
            release.wait(timeout=3)
            return Mock()

        api.client.side_effect = slow_client
        stream = SpeechStream(api, Mock())
        try:
            self.assertTrue(entered.wait(timeout=1))
            for _ in range(50):
                stream.send(bytes(2560))
            with self.assertRaisesRegex(RuntimeError, 'conexão'):
                stream.send(bytes(2560))
            stream.cancel()
        finally:
            release.set()
            stream.thread.join(timeout=2)
        self.assertFalse(stream.thread.is_alive())
        api.config.assert_not_called()

    def test_request_iterator_preserves_pcm_and_half_closes_after_draining(self):
        # Mantém a thread de rede inativa; verifica o contrato do gerador gRPC.
        with patch('threading.Thread.start'):
            api = SimpleNamespace(speech=SimpleNamespace(StreamingRecognizeRequest=lambda **kw: kw))
            stream = SpeechStream(api, Mock())
        pcm = bytes(range(256)) * 20
        stream.send(pcm)
        stream.finish()
        requests = list(stream._requests())
        self.assertEqual(b''.join(r['audio_content'] for r in requests), pcm)
        self.assertEqual(len(requests), 2)
        self.assertTrue(all(len(r['audio_content']) <= 2560 for r in requests))


if __name__ == '__main__':
    unittest.main()
