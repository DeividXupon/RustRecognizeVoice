"""Synthetic fixtures for tts scenarios."""

import io
import threading
import time
import wave


def wav(rate=24000, channels=1):
    data = io.BytesIO()
    with wave.open(data, "wb") as writer:
        writer.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        writer.writeframes(b"\x01\x00" * rate * channels)
    return data.getvalue()


def wait_until(predicate):
    deadline = time.monotonic() + 2
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.005)
    return predicate()


def mock_audio(post, audio=None):
    http = post.return_value.__enter__.return_value
    http.status_code = 200
    http.iter_content.return_value = [wav() if audio is None else audio]
    return http


class FakePlayer:
    def __init__(self):
        self.active = True
        self.stopped = threading.Event()
        self.error = None

    def stop(self):
        self.active = False
        self.stopped.set()

    def completion_error(self):
        return self.error
