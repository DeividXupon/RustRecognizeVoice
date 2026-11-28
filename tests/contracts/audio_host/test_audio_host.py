"""IPC contracts exercised with a real child process, independent of Windows hardware."""

import io
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
import numpy as np
from xupon.adapters.audio.windows_host.client import (
    AudioHost,
    AudioHostError,
    _packet,
    _read_exact,
    MAX_PACKET,
)
from xupon.voice_interaction.devices.events import parse_host_event

FAKE_HOST = r"""
import json,struct,sys
inp,out=sys.stdin.buffer,sys.stdout.buffer
mode=sys.argv[1]
def emit(kind,payload):
 p=struct.pack('<IB',len(payload)+1,kind)+payload
 for i in range(0,len(p),7): out.write(p[i:i+7]);out.flush()
def event(**fields): emit(4,json.dumps(fields).encode())
def capture(generation,value): emit(3,struct.pack('<QQQ',generation,1,123000)+struct.pack('<160h',*([value]*160)))
def exact(n):
 b=bytearray()
 while len(b)<n:
  x=inp.read(n-len(b))
  if not x: raise EOFError()
  b.extend(x)
 return bytes(b)
event(event='ready',generation=7,waiting=False,input_name='Default mic',output_name='Default speakers',aec_ready=False)
capture(7,16384)
event(event='aec',ready=True)
tid=None;frames=0
try:
 while True:
  size=struct.unpack('<I',exact(4))[0];p=exact(size)
  if p[0]==1:
   c=json.loads(p[1:]);cmd=c['command']
   if cmd=='shutdown': break
   if cmd=='begin':
    tid=c['turn_id'];frames=0
    if mode=='device':
     event(event='device_changed',generation=8,waiting=False,input_name='Replacement mic',output_name='Replacement speakers',aec_ready=False)
     capture(7,30000);capture(8,8192)
    if mode=='error': event(event='error',turn_id=tid,message='Saída padrão muda.')
   elif cmd=='finish' and tid==c['turn_id']: event(event='drained',turn_id=tid,played_frames=frames)
   elif cmd=='cancel' and tid==c['turn_id']: event(event='cancelled',turn_id=tid,played_frames=0);tid=None
  elif p[0]==2:
   incoming=struct.unpack('<Q',p[1:9])[0]
   if incoming==tid:
    frames+=(len(p)-9)//2
    if mode!='stall': event(event='progress',turn_id=tid,played_frames=frames)
except EOFError: pass
"""


class FragmentedReader(io.BytesIO):
    def read(self, size=-1):
        return super().read(min(size, 3))


class AudioHostTests(unittest.TestCase):
    def test_native_progress_rejects_invalid_fields_and_preserves_extensions(
        self,
    ) -> None:
        """Given a synthetic native audio connection,
        When progress fields include an invalid type or an extension,
        Then invalid cursors are rejected and valid extensions survive.

        A bool cannot be a frame cursor. A newer host may add fields to valid progress packets.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_audio_host.py#L67-L73
        """
        progress = {
            "event": "progress",
            "turn_id": 2**64 - 1,
            "played_frames": 0,
            "sample_clock": 41,
        }
        self.assertEqual(parse_host_event(progress), progress)
        for invalid in (
            {"played_frames": True},
            {"turn_id": "12"},
            {"ready": 1},
            {"event": None},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_host_event({**progress, **invalid})

    def host(self, mode="normal"):
        def spawn(_argv, **kwargs):
            return subprocess.Popen(
                [sys.executable, "-u", "-c", FAKE_HOST, mode], **kwargs
            )

        host = AudioHost(executable=Path(__file__), process_factory=spawn)
        self.addCleanup(host.close)
        return host

    def wait_event(self, host, predicate):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            event = host.poll_output()
            if event is not None and predicate(event):
                return event
            time.sleep(0.002)
        self.fail("Expected event did not arrive")

    def test_fragmented_packet_and_eof(self) -> None:
        """Given a synthetic native audio connection,
        When a packet arrives in fragments or ends early,
        Then the reader assembles complete bytes and reports premature EOF.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_audio_host.py#L91-L94
        """
        self.assertEqual(_read_exact(FragmentedReader(b"abcdefgh"), 8), b"abcdefgh")
        with self.assertRaises(EOFError):
            _read_exact(FragmentedReader(b"a"), 2)
        with self.assertRaises(AudioHostError):
            _packet(2, b"x" * MAX_PACKET)

    def test_real_pipe_pcm_and_aec_readiness(self) -> None:
        """Given a synthetic native audio connection,
        When the host sends PCM and AEC readiness through a pipe,
        Then the client exposes the samples and updated interruption capability.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_audio_host.py#L96-L103
        """
        host = self.host()
        self.wait_event(host, lambda e: e.get("event") == "aec")
        self.assertTrue(host.supports_barge_in)
        self.assertEqual(host.name, "Default mic")
        self.assertEqual(host.output_name, "Default speakers")
        np.testing.assert_array_equal(
            host.read(timeout=1), np.full(160, 0.5, np.float32)
        )
        self.assertFalse(host.waiting)

    def test_u64_pcm_progress_and_drain_event_contract(self) -> None:
        """Given a synthetic native audio connection,
        When the host acknowledges a 64-bit output ID,
        Then progress and drain are correlated with that output.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_audio_host.py#L105-L114
        """
        host = self.host()
        turn = 2**64 - 2
        host.begin_output(turn)
        self.assertTrue(host.write_output(turn, b"\0\0" * 50001))
        host.finish_output(turn)
        event = self.wait_event(host, lambda e: e.get("event") == "drained")
        self.assertEqual(event["turn_id"], turn)
        self.assertEqual(event["played_frames"], 50001)
        self.assertFalse(host.write_output(turn, b"\0\0"))

    def test_cancel_unblocks_bounded_writer_and_discards_stale_audio(self) -> None:
        """Given a synthetic native audio connection,
        When output backpressure blocks a writer and the turn is cancelled,
        Then the writer is released and stale audio is dropped.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_audio_host.py#L116-L130
        """
        host = self.host("stall")
        host.begin_output(9)
        results = []
        thread = threading.Thread(
            target=lambda: results.append(host.write_output(9, b"\0\0" * 96000))
        )
        thread.start()
        deadline = time.monotonic() + 2
        while host._sent < 48000 and time.monotonic() < deadline:
            time.sleep(0.002)
        self.assertTrue(thread.is_alive())
        self.assertLessEqual(host._sent, 48000)
        host.cancel_output(9)
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, [False])
        self.wait_event(host, lambda e: e.get("event") == "cancelled")

    def test_device_generation_rejects_queued_old_endpoint_samples(self) -> None:
        """Given a synthetic native audio connection,
        When the endpoint generation changes,
        Then queued samples from the old endpoint are discarded.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_audio_host.py#L132-L141
        """
        host = self.host("device")
        self.wait_event(host, lambda e: e.get("event") == "aec")
        generation = host.generation
        host.begin_output(10)
        self.wait_event(host, lambda e: e.get("event") == "device_changed")
        self.assertGreater(host.generation, generation)
        self.assertEqual(host.name, "Replacement mic")
        self.assertFalse(host.supports_barge_in)
        np.testing.assert_array_equal(
            host.read(timeout=1), np.full(160, 0.25, np.float32)
        )

    def test_error_stops_feeding_affected_output(self) -> None:
        """Given a synthetic native audio connection,
        When the host reports an output error,
        Then the affected output accepts no further samples.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_audio_host.py#L143-L148
        """
        host = self.host("error")
        host.begin_output(11)
        event = self.wait_event(host, lambda e: e.get("event") == "error")
        self.assertEqual(event["turn_id"], 11)
        self.assertFalse(host.write_output(11, b"\0\0"))

    def test_context_manager_closes_child_and_is_idempotent(self) -> None:
        """Given a synthetic native audio connection,
        When the context exits and is closed again,
        Then the child is reaped and repeated cleanup succeeds.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_audio_host.py#L150-L155
        """
        with self.host() as host:
            process = host._process
            self.assertIsNone(process.poll())
        self.assertIsNotNone(process.poll())
        host.close()

    def test_turn_id_and_pcm_validation(self) -> None:
        """Given a synthetic native audio connection,
        When a caller supplies an invalid turn ID or PCM payload,
        Then the client rejects the packet.

        Source: https://github.com/DeividXupon/RustRecognizeVoice/blob/5d88fa0ba9d681c17b6924c17508cea378e36016/tests/backend/test_audio_host.py#L157-L161
        """
        host = self.host()
        for bad in [-1, 2**64, True, "1"]:
            with self.assertRaises(ValueError):
                host.begin_output(bad)
        with self.assertRaises(ValueError):
            host.write_output(1, b"x")
