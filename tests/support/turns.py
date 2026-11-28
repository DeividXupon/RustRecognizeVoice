"""Synthetic fixtures for pipeline scenarios."""

import asyncio
import queue
import threading
import time


PCM = b"\x01\x00" * 2400


SILENT_INPUT = bytes(2560)


VOICE_INPUT = b"\x01\x00" * 1280


def wait_until(predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


async def gate(event):
    while not event.is_set():
        await asyncio.sleep(0.005)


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
    def __init__(
        self, release, research_release=None, research_phase="done", error=False
    ):
        super().__init__(release, error)
        self.research_release = research_release
        self.research_phase = research_phase

    async def stream(self, question, history):
        self.calls.append((question, history))
        try:
            if self.research_release:
                await gate(self.research_release)
            yield dict(
                event="research",
                phase="searching",
                query="Consulta pública",
                message="Pesquisando",
            )
            if self.research_phase != "done":
                yield dict(
                    event="research",
                    phase=self.research_phase,
                    query="Consulta pública",
                )
            await gate(self.release)
            if self.research_phase == "done":
                yield dict(
                    event="research",
                    phase="done",
                    query="Consulta pública",
                    sources=[dict(title="Fonte", url="https://example.com")],
                )
            if self.error:
                raise RuntimeError("detalhe privado")
            yield "Resposta pesquisada."
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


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
