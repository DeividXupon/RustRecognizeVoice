"""Cliente IPC do host WASAPI residente. Captura e reprodução não passam pelo WSLg."""

import json
from pathlib import Path
import queue
import struct
import subprocess
import threading
import time

import numpy as np

MAX_PACKET = 65536
COMMAND, OUTPUT_PCM, CAPTURE_PCM, EVENT = 1, 2, 3, 4
MAX_BUFFER_FRAMES = 48000  # dois segundos na taxa de saída de 24 kHz


class AudioHostError(RuntimeError):
    pass


def _packet(kind, payload):
    if not payload or len(payload) + 1 > MAX_PACKET:
        raise AudioHostError("Pacote de áudio inválido.")
    return struct.pack('<IB', len(payload) + 1, kind) + payload


def _read_exact(source, length):
    result = bytearray()
    while len(result) < length:
        data = source.read(length - len(result))
        if not data:
            raise EOFError()
        result.extend(data)
    return bytes(result)


class AudioHost:
    sample_rate = 16000

    def __init__(self, executable=None, status=None, process_factory=subprocess.Popen,
                 diagnostic_silence=False):
        self.name = "Microfone padrão do Windows"
        self.output_name = "Saída padrão do Windows"
        self.waiting = True
        self.generation = 0
        self.supports_barge_in = False
        self._wire_generation = 0
        self._status = status
        self._capture = queue.Queue(maxsize=100)
        self._events = queue.Queue(maxsize=512)
        self._capture_sequence = 0
        self._ready = threading.Event()
        self._closed = threading.Event()
        self._write_lock = threading.Lock()
        self._condition = threading.Condition()
        self._error = None
        self._output_turn = None
        self._sent = self._played = 0
        self._process = None
        self._log = None
        path = Path(executable or '.runtime/audio-host/xupon-audio-host.exe').resolve()
        if not path.is_file():
            raise AudioHostError("Prepare o áudio Windows: bash scripts/setup-audio-host.sh")
        try:
            Path('logs').mkdir(exist_ok=True)
            self._log = open('logs/audio-host.log', 'ab', buffering=0)
            argv = [str(path)] + (['--diagnostic-silence'] if diagnostic_silence else [])
            self._process = process_factory(argv, stdin=subprocess.PIPE,
                                           stdout=subprocess.PIPE, stderr=self._log, bufsize=0)
            self._thread = threading.Thread(target=self._read, name='xupon-audio-host', daemon=True)
            self._thread.start()
            if not self._ready.wait(15):
                raise AudioHostError("O host de áudio Windows não iniciou em 15 segundos.")
            if self._error:
                raise AudioHostError(self._error)
        except Exception:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()

    def _send(self, kind, payload):
        if self._closed.is_set() or self._error:
            raise AudioHostError(self._error or "Host de áudio encerrado.")
        try:
            with self._write_lock:
                packet = memoryview(_packet(kind, payload))
                while packet:
                    count = self._process.stdin.write(packet)
                    if not count:
                        raise OSError("audio host pipe closed")
                    packet = packet[count:]
                self._process.stdin.flush()
        except (OSError, ValueError) as error:
            raise AudioHostError("A conexão com o áudio Windows foi encerrada.") from error

    def _command(self, command, **fields):
        self._send(COMMAND, json.dumps(dict(command=command, **fields)).encode())

    def _clear_capture(self):
        while True:
            try:
                self._capture.get_nowait()
            except queue.Empty:
                break

    def _event(self, event):
        kind = event.get('event')
        if kind in ('ready', 'device_changed'):
            self._wire_generation = event['generation']
            self._capture_sequence = 0
            self.generation += 1
            self.name = event.get('input_name', self.name)
            self.output_name = event.get('output_name', self.output_name)
            self.waiting = bool(event.get('waiting', False))
            self.supports_barge_in = bool(event.get('aec_ready', False))
            self._clear_capture()
            if self._status:
                self._status(self.waiting, event.get('message', ''), self.name)
            self._ready.set()
        elif kind == 'aec':
            self.supports_barge_in = bool(event.get('ready', False))
        elif kind == 'capture_gap':
            self.generation += 1
            self._capture_sequence = max(self._capture_sequence,
                                         int(event.get('discard_through_sequence', 0)))
            self._clear_capture()
        elif kind == 'fatal':
            self._error = event.get('message', 'O áudio Windows foi encerrado.')
            self.waiting = True
            self.supports_barge_in = False
            self._ready.set()
        with self._condition:
            if event.get('turn_id') == self._output_turn:
                self._played = max(self._played, int(event.get('played_frames', self._played)))
                if kind in ('drained', 'cancelled', 'error'):
                    self._output_turn = None
                self._condition.notify_all()
        self._queue_event(event)

    def _queue_event(self, event):
        try:
            self._events.put_nowait(event)
        except queue.Full:
            self._error = 'O painel deixou de consumir os eventos de áudio.'
            raise ValueError('audio event consumer stalled')

    def _read(self):
        try:
            while not self._closed.is_set():
                length = struct.unpack('<I', _read_exact(self._process.stdout, 4))[0]
                if not 1 < length <= MAX_PACKET:
                    raise ValueError('invalid packet size')
                data = _read_exact(self._process.stdout, length)
                if data[0] == EVENT:
                    self._event(json.loads(data[1:].decode('utf-8')))
                elif data[0] == CAPTURE_PCM:
                    if len(data) < 27 or (len(data) - 25) % 2:
                        raise ValueError('invalid capture frame')
                    generation, sequence, qpc_100ns = struct.unpack('<QQQ', data[1:25])
                    if generation != self._wire_generation or sequence <= self._capture_sequence:
                        continue
                    self._capture_sequence = sequence
                    pcm = np.frombuffer(data[25:], dtype='<i2').astype(np.float32) / 32768.0
                    try:
                        self._capture.put_nowait(pcm)
                    except queue.Full:
                        self.generation += 1
                        self._clear_capture()
                        self._capture.put_nowait(pcm)
                        self._queue_event(dict(event='capture_gap', message='Fila de captura excedida.'))
                else:
                    raise ValueError('unknown audio host packet')
        except (EOFError, OSError, ValueError, TypeError, KeyError):
            if not self._closed.is_set():
                self._error = self._error or 'O host de áudio Windows perdeu a conexão. Consulte logs/audio-host.log.'
                self.waiting = True
                self.supports_barge_in = False
                try:
                    self._events.put_nowait(dict(event='fatal', message=self._error))
                except queue.Full:
                    pass  # read()/write_output() surface the fatal consumer error.
                with self._condition:
                    self._condition.notify_all()
        finally:
            self._ready.set()

    def read(self, timeout=0.02):
        if self._error:
            raise AudioHostError(self._error)
        try:
            return self._capture.get(timeout=timeout)
        except queue.Empty:
            return None

    def begin_output(self, turn_id):
        if type(turn_id) is not int or not 0 <= turn_id < 2**64:
            raise ValueError('turn_id precisa ser u64')
        with self._condition:
            self._output_turn = turn_id
            self._sent = self._played = 0
            self._condition.notify_all()
        self._command('begin', turn_id=turn_id)

    def write_output(self, turn_id, pcm):
        if not isinstance(pcm, (bytes, bytearray, memoryview)) or len(pcm) % 2:
            raise ValueError('A saída precisa ser PCM mono int16 a 24 kHz.')
        for offset in range(0, len(pcm), 4800):
            chunk = bytes(pcm[offset:offset+4800])
            with self._condition:
                deadline = time.monotonic() + 10
                while self._sent - self._played + len(chunk)//2 > MAX_BUFFER_FRAMES:
                    if self._closed.is_set() or self._error:
                        raise AudioHostError(self._error or 'Host encerrado.')
                    if self._output_turn != turn_id:
                        return False
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise AudioHostError('A saída Windows deixou de consumir áudio.')
                    self._condition.wait(min(.1, remaining))
                if self._output_turn != turn_id:
                    return False
                self._sent += len(chunk)//2
            self._send(OUTPUT_PCM, struct.pack('<Q', turn_id) + chunk)
        return True

    def finish_output(self, turn_id):
        self._command('finish', turn_id=turn_id)

    def cancel_output(self, turn_id):
        with self._condition:
            if self._output_turn == turn_id:
                self._output_turn = None
            self._condition.notify_all()
        self._command('cancel', turn_id=turn_id)

    def poll_output(self):
        try:
            return self._events.get_nowait()
        except queue.Empty:
            return None

    def close(self):
        if self._closed.is_set():
            return
        try:
            if self._process and self._process.poll() is None and not self._error:
                self._command('shutdown')
        except AudioHostError:
            pass
        self._closed.set()
        with self._condition:
            self._condition.notify_all()
        if self._process:
            try:
                self._process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=3)
            for pipe in (self._process.stdin, self._process.stdout):
                if pipe:
                    pipe.close()
        if getattr(self, '_thread', None):
            self._thread.join(timeout=1)
        if self._log:
            self._log.close()
