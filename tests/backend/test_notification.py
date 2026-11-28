import array
import io
import threading
import time
import unittest
import wave

from xupon.voice_interaction.speech_output.chime import NotificationSound, chime_wav


class Backend:
    def __init__(self):
        self.prepared = threading.Event()
        self.playing = threading.Event()
        self.release = threading.Event()
        self.closed = threading.Event()
        self.count = 0
        self.fail = False

    def prepare(self):
        self.prepared.set()

    def play(self):
        self.count += 1
        self.playing.set()
        if self.fail:
            raise RuntimeError('output unavailable')
        self.release.wait(timeout=2)

    def close(self):
        self.closed.set()


def wait_until(predicate):
    deadline = time.monotonic() + 2
    while not predicate() and time.monotonic() < deadline:
        time.sleep(.005)
    return predicate()


class NotificationTests(unittest.TestCase):
    def test_chime_is_short_pcm_with_no_clipping_or_abrupt_edges(self):
        with wave.open(io.BytesIO(chime_wav())) as wav:
            self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()), (1, 2, 44100))
            self.assertAlmostEqual(wav.getnframes() / wav.getframerate(), .24)
            samples = array.array('h', wav.readframes(wav.getnframes()))
        self.assertEqual(samples[0], 0)
        self.assertLess(abs(samples[-1]), 10)
        self.assertGreater(max(abs(value) for value in samples), 2000)
        self.assertLess(max(abs(value) for value in samples), 20000)

    def test_playback_does_not_block_caller_or_queue_duplicate_requests(self):
        backend = Backend()
        sound = NotificationSound(lambda: backend)
        try:
            self.assertTrue(sound.ready.wait(timeout=2))
            context = {'id': 1, 'reason': 'Pausa sem fala · 512ms'}
            self.assertTrue(sound.play(context))
            self.assertTrue(backend.playing.wait(timeout=2))
            self.assertIsNone(sound.poll_played())
            self.assertFalse(sound.play())
            self.assertEqual(backend.count, 1)
            backend.release.set()
            self.assertTrue(wait_until(lambda: not sound.busy.is_set()))
            self.assertEqual(sound.poll_played(), context)
            self.assertIsNone(sound.poll_played())
        finally:
            backend.release.set()
            sound.close()
        self.assertTrue(backend.closed.is_set())
        self.assertFalse(sound.thread.is_alive())
        self.assertFalse(sound.play())

    def test_output_keeps_3500_ms_between_sounds(self):
        backend = Backend()
        backend.release.set()
        clock = [0.0]
        sound = NotificationSound(lambda: backend, clock=lambda: clock[0])
        try:
            self.assertTrue(sound.ready.wait(timeout=2))
            sound.play()
            self.assertTrue(wait_until(lambda: not sound.busy.is_set()))
            self.assertEqual(backend.count, 1)
            clock[0] = 3.499
            sound.play()
            self.assertTrue(wait_until(lambda: not sound.busy.is_set()))
            self.assertEqual(backend.count, 1)
            clock[0] = 3.5
            sound.play()
            self.assertTrue(wait_until(lambda: not sound.busy.is_set()))
            self.assertEqual(backend.count, 2)
        finally:
            sound.close()

    def test_failed_playback_is_reported_once_without_leaving_a_player_running(self):
        backend = Backend()
        backend.fail = True
        sound = NotificationSound(lambda: backend)
        try:
            self.assertTrue(sound.ready.wait(timeout=2))
            sound.play()
            self.assertTrue(backend.closed.wait(timeout=2))
            self.assertIn('captura continua', sound.poll_error())
            self.assertIsNone(sound.poll_error())
            self.assertIsNone(sound.poll_played())
            self.assertFalse(sound.play())
        finally:
            sound.close()


if __name__ == '__main__':
    unittest.main()
