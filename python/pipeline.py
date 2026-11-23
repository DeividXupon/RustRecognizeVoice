"""Sessões por voz: captura independente, rede assíncrona e saída incremental.

O loop de captura é dono de turnos/contexto; o loop asyncio é dono da rede e do
player. Eventos com ID antigo nunca alteram a sessão atual. stdout pertence à TUI.
"""

import asyncio
from collections import deque
from contextlib import ExitStack, aclosing
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import queue
import re
import threading
import time
import wave

import numpy as np
from error_audio import load_error_clip

FAST_TEXT_SECONDS = 0.3


def load_config():
    config = json.loads(Path("config/pipeline.json").read_text())
    config.setdefault("conversation_initial_minutes", 60)
    config.setdefault("conversation_extension_minutes", 20)
    config.setdefault("conversation_file", "data/conversation.json")
    config.setdefault("hesitation_seconds", 8)
    for key, lower, upper in (("followup_seconds", 1, 60),
                              ("hesitation_seconds", 4, 15),
                              ("conversation_initial_minutes", 1, 1440),
                              ("conversation_extension_minutes", 1, 1440),
                              ("audio_queue_chunks", 2, 100)):
        if type(config[key]) is not int or not lower <= config[key] <= upper:
            raise ValueError("Confira config/pipeline.json: " + key)
    for key in ("metrics_file", "conversation_file"):
        if not isinstance(config[key], str) or not config[key].strip():
            raise ValueError("Confira config/pipeline.json: " + key)
    return config


class Metrics:
    def __init__(self, turn_id, path, clock=time.monotonic):
        self.id, self.path, self.clock = turn_id, path, clock
        self.start = clock()
        self.marks = {}
        self.lock = threading.Lock()
        self.written = False

    def mark(self, name, replace=False):
        with self.lock:
            if replace or name not in self.marks:
                self.marks[name] = round((self.clock() - self.start) * 1000, 2)

    def finish(self, outcome):
        with self.lock:
            if self.written:
                return
            self.written = True
            row = dict(turn_id=self.id, outcome=outcome, marks_ms=dict(self.marks))
            if "reply_started" in self.marks and "last_user_speech" in self.marks:
                row["response_latency_ms"] = round(self.marks["reply_started"] - self.marks["last_user_speech"], 2)
        try:
            path = Path(self.path)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as output:
                output.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            pass  # Telemetria nunca interrompe o áudio; não registra texto ou credenciais.


class SpeechOnset:
    """Confirma fala local antes de abrir STT na janela de continuação."""

    def __init__(self, vad=None):
        from transcription import SileroVad
        self.vad = vad or SileroVad()
        self.reset()

    def reset(self):
        self.vad.reset()
        self.pending = bytearray()
        self.candidate_ms = 0

    def feed(self, pcm):
        self.pending.extend(pcm)
        while len(self.pending) >= 1024:
            frame = bytes(self.pending[:1024])
            del self.pending[:1024]
            self.candidate_ms = self.candidate_ms + 32 if self.vad.probability(frame) >= .6 else 0
            if self.candidate_ms >= 96:
                return True
        return False


@dataclass
class Turn:
    id: int
    question: str
    history: list
    metrics: Metrics
    suppressed: bool = False
    cancelled: bool = False
    text: str = ""
    preset_committed: bool = False
    research_failed: bool = False
    response_finished: bool = False
    research_started: asyncio.Event = field(default_factory=asyncio.Event)
    research_found: asyncio.Event = field(default_factory=asyncio.Event)
    found_task: object = None
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    audio_tasks: set = field(default_factory=set)
    conversation_id: str = ""
    speaker: object = None
    clarify: bool = False
    waiting_allowed: asyncio.Event = field(default_factory=asyncio.Event)
    fast_text: bool = False


class PlaybackLevels:
    """Envelope PCM de 20 ms, consultado pelo relógio de reprodução do Windows."""

    def __init__(self):
        # O host aceita apenas 2 s à frente. A margem também cobre o pacote
        # pendente e eventos agrupados, sem guardar áudio de respostas inteiras.
        self.windows = deque(maxlen=256)
        self.pending = bytearray()
        self.frames = 0
        self.played = 0

    @staticmethod
    def rms(pcm):
        if not pcm:
            return -90.0
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        power = float(np.mean(samples * samples))
        return max(-90.0, 10 * math.log10(power)) if power else -90.0

    def feed(self, pcm):
        self.pending.extend(pcm)
        while len(self.pending) >= 960:
            self.windows.append((self.frames, self.frames + 480,
                                 self.rms(self.pending[:960])))
            self.frames += 480
            del self.pending[:960]

    def level(self, played):
        # Sem avanço do dispositivo (por exemplo, aguardando mais TTS), não
        # prolonga artificialmente a última vogal que já saiu no headset.
        if played <= self.played:
            return -90.0
        self.played = played
        while self.windows and self.windows[0][1] < played:
            self.windows.popleft()
        if self.windows:
            start, end, level = self.windows[0]
            if start < played <= end:
                return level
        if self.frames < played <= self.frames + len(self.pending) // 2:
            return self.rms(self.pending)
        return -90.0


class AsyncOutput:
    """Uma saída compartilhada para voz, presets e avisos; espera drenagem real."""

    def __init__(self, host, publish):
        self.host, self.publish = host, publish
        self.lock = asyncio.Lock()
        self.pending = {}
        self.serial = 0
        self.active_turn = None
        self.closed = False
        self.events_task = asyncio.create_task(self._events())

    async def _events(self):
        while not self.closed:
            for _ in range(128):
                event = self.host.poll_output()
                if event is None:
                    break
                kind = event.get("event", event.get("kind"))
                if kind == "device_changed":
                    self.publish("_device_changed", details=event)
                state = self.pending.get(event.get("turn_id"))
                if state is None or state["done"].is_set():
                    continue
                if kind == "started" and not state["started"].is_set():
                    state["started"].set()
                    state["on_start"]()
                if kind in ("started", "progress") and state["started"].is_set():
                    turn = state["turn"]
                    if (state["levels"] is not None and not state["done"].is_set()
                            and not turn.cancelled and not turn.suppressed):
                        state["meter_active"] = True
                        self.publish("voice_level", id=turn.id, playing=True,
                                     level_db=state["levels"].level(event.get("played_frames", 0)))
                elif kind in ("drained", "cancelled", "error"):
                    state["error"] = event.get("message", "Saída de áudio indisponível.") if kind == "error" else None
                    state["done"].set()
                    self._reset_meter(state)
            await asyncio.sleep(.01)

    def _reset_meter(self, state):
        if state["meter_active"]:
            state["meter_active"] = False
            self.publish("voice_level", id=state["turn"].id, playing=False, level_db=-90.0)

    async def play(self, turn, chunks, on_start, skip=None, on_commit=None, meter=True):
        from audio_host import AudioHostError
        async with self.lock:
            if turn.cancelled or turn.suppressed or (skip and skip()):
                return False
            self.serial += 1
            output_id = (turn.id << 32) | self.serial
            state = dict(started=asyncio.Event(), done=asyncio.Event(), error=None, on_start=on_start,
                         turn=turn, levels=PlaybackLevels() if meter else None, meter_active=False)
            self.pending[output_id] = state
            self.active_turn = turn.id
            try:
                if on_commit:
                    on_commit()
                await asyncio.to_thread(self.host.begin_output, output_id)
                frames = 0
                async for pcm in chunks:
                    if turn.cancelled or turn.suppressed:
                        raise asyncio.CancelledError()
                    if len(pcm) % 2:
                        raise ValueError("O TTS retornou PCM incompleto.")
                    for offset in range(0, len(pcm), 4800):
                        chunk = pcm[offset:offset + 4800]
                        if state["levels"] is not None:
                            state["levels"].feed(chunk)
                        frames += len(chunk) // 2
                        await asyncio.to_thread(self.host.write_output, output_id, chunk)
                        if state["error"]:
                            raise AudioHostError(state["error"])
                await asyncio.to_thread(self.host.finish_output, output_id)
                await asyncio.wait_for(state["done"].wait(), timeout=frames / 24000 + 5)
                if state["error"]:
                    raise AudioHostError(state["error"])
                return True
            finally:
                # Limpa também o buffer nativo: pacotes já enviados não podem voltar.
                state["done"].set()
                self._reset_meter(state)
                try:
                    await asyncio.to_thread(self.host.cancel_output, output_id)
                finally:
                    self.pending.pop(output_id, None)
                    self.active_turn = None

    async def close(self):
        self.closed = True
        self.events_task.cancel()
        await asyncio.gather(self.events_task, return_exceptions=True)


async def pcm_chunks(data):
    for offset in range(0, len(data), 4800):
        yield data[offset:offset + 4800]


class ResponseRuntime:
    """Um loop asyncio reutilizado; cancelar um pedido libera a rede para o próximo."""

    def __init__(self, host, answers, voice, bank, publish, queue_chunks=40):
        self.host, self.answers, self.voice, self.bank = host, answers, voice, bank
        self.error_clip = load_error_clip()
        self.publish, self.queue_chunks = publish, queue_chunks
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.current = None
        self.task = None
        self.output = None
        self.last_chime = -math.inf
        self.chime_tasks = set()
        self.thread = threading.Thread(target=self._run, name="xupon-pipeline", daemon=True)
        self.thread.start()
        if not self.ready.wait(5):
            raise RuntimeError("O pipeline de voz não iniciou.")

    def _run(self):
        asyncio.set_event_loop(self.loop)
        async def initialize():
            self.output = AsyncOutput(self.host, self.publish)
            self.ready.set()
        self.loop.run_until_complete(initialize())
        self.loop.run_forever()
        self.loop.close()

    def start(self, turn):
        def schedule():
            self._cancel()
            self.current = turn
            self.task = asyncio.create_task(self._respond(turn))
        self.loop.call_soon_threadsafe(schedule)

    def _cancel(self):
        for task in tuple(self.chime_tasks):
            task.cancel()
        if self.current:
            self.current.cancelled = True
        if self.task and not self.task.done():
            self.task.cancel()

    def cancel(self):
        self.loop.call_soon_threadsafe(self._cancel)

    def stop_voice(self):
        def stop():
            for task in tuple(self.chime_tasks):
                task.cancel()
            turn = self.current
            if turn and not turn.cancelled:
                turn.suppressed = True
                for task in tuple(turn.audio_tasks):
                    task.cancel()
                self.publish("voice", id=turn.id, phase="cancelled")
        self.loop.call_soon_threadsafe(stop)

    async def _play_preset(self, turn, clip, research=False, found=False):
        metric = "research_found" if found else "research_preset" if research else "preset"
        committed_here = False
        try:
            with wave.open(str(clip["path"]), "rb") as reader:
                pcm = reader.readframes(reader.getnframes())
            def started():
                self.bank.played(clip)
                turn.metrics.mark(metric + "_started")
                self.publish("voice", id=turn.id, phase="waiting", message=clip["label"])
            def committed():
                nonlocal committed_here
                committed_here = True
                turn.preset_committed = True
            def skip():
                if found:
                    # A confirmação precede a resposta mesmo se o TTS ficou
                    # pronto enquanto a fonte era anunciada.
                    return turn.research_failed or turn.response_finished
                return (turn.fast_text or turn.ready.is_set() or turn.research_found.is_set()
                        or (research and (turn.text.strip() or turn.research_failed
                                          or turn.response_finished)))
            if await self.output.play(turn, pcm_chunks(pcm), started, skip=skip,
                                      on_commit=committed):
                turn.metrics.mark(metric + "_drained")
                self.publish("voice", id=turn.id, phase="generating")
                return True
        except asyncio.CancelledError:
            raise
        except Exception:
            self.publish("notice", message="Áudio de espera indisponível; a resposta continua.", error=False)
        finally:
            if committed_here:
                turn.preset_committed = False
        return False

    async def _filler(self, turn):
        # Mesmo com delay_ms menor, dê ao texto a janela completa de 300 ms.
        await asyncio.sleep(max(self.bank.delay_s, FAST_TEXT_SECONDS))
        await turn.waiting_allowed.wait()
        if turn.fast_text or turn.clarify or turn.ready.is_set() or turn.suppressed or turn.cancelled or turn.research_found.is_set():
            return
        clip = self.bank.choose()
        if clip is None or not await self._play_preset(turn, clip):
            return
        research_clip = self.bank.research_clip()
        if research_clip is None:
            return
        # O aviso específico nunca substitui nem sobrepõe a primeira fala de
        # espera. O task é cancelado assim que chega a resposta ou o usuário
        # interrompe; pesquisas concluídas podem ainda aguardar a redação final.
        if turn.response_finished or turn.research_found.is_set():
            return
        await turn.research_started.wait()
        await asyncio.sleep(.4)
        if (turn.response_finished or turn.text.strip() or turn.ready.is_set()
                or turn.suppressed or turn.cancelled or turn.research_failed
                or turn.research_found.is_set()):
            return
        if await self._play_preset(turn, research_clip, research=True):
            await self._play_research_loop(turn)

    async def _announce_research_found(self, turn):
        clip = self.bank.research_found_clip()
        if clip is None or not await self._play_preset(turn, clip, found=True):
            return
        # O gate da resposta aguarda somente o aviso falado. O cantarolar e a
        # digitação continuam canceláveis em uma tarefa separada, sem segurar
        # a resposta até o fim de um loop.
        if not (turn.ready.is_set() or turn.cancelled or turn.suppressed
                or turn.research_failed or turn.response_finished):
            background = asyncio.create_task(self._play_research_loop(turn, after_found=True))
            turn.audio_tasks.add(background)

    async def _play_research_loop(self, turn, after_found=False):
        from tts import research_loop_pcm
        clip = self.bank.research_loop()
        if clip is None:
            return

        def finished():
            return (turn.ready.is_set() or turn.cancelled or turn.suppressed
                    or turn.research_failed or turn.response_finished
                    or (turn.research_found.is_set() and not after_found))

        if finished():
            return
        playback = None
        try:
            pcm = research_loop_pcm(clip)

            async def repeating():
                # Mantém uma pequena margem para o WASAPI sem acumular ciclos
                # completos: a fala pronta pode assumir a saída imediatamente.
                loop = asyncio.get_running_loop()
                started, sent_seconds = loop.time(), 0.0
                while True:
                    for offset in range(0, len(pcm), 4800):
                        chunk = pcm[offset:offset + 4800]
                        yield chunk
                        sent_seconds += len(chunk) / 48000
                        await asyncio.sleep(max(0, sent_seconds - (loop.time() - started) - .3))

            def started():
                turn.metrics.mark("research_typing_started")
                self.publish("voice", id=turn.id, phase="waiting", message=clip["label"])

            playback = asyncio.create_task(self.output.play(
                turn, repeating(), started, skip=finished, meter=False))
            while not playback.done() and not finished():
                await asyncio.wait((playback,), timeout=.02)
            if playback.done():
                await playback
        except asyncio.CancelledError:
            raise
        except Exception:
            self.publish("notice", message="Som de pesquisa indisponível; a resposta continua.", error=False)
        finally:
            if playback is not None:
                # O loop não é um preset falado: não precisa terminar antes de
                # a resposta tocar. cancel_output descarta também o PCM nativo.
                if (not turn.cancelled and not turn.suppressed and not turn.response_finished
                        and (not playback.done() or not turn.ready.is_set())):
                    self.publish("voice", id=turn.id, phase="generating")
                if not playback.done() and not playback.cancelling():
                    playback.cancel()
                await asyncio.gather(playback, return_exceptions=True)

    async def _speak(self, turn, text_queue):
        async def text_stream(first):
            yield first
            while True:
                item = await text_queue.get()
                if item is None:
                    return
                yield item
        audio_queue = asyncio.Queue(maxsize=self.queue_chunks)

        async def synthesize():
            try:
                # Pesquisa pode durar mais que o timeout de uma conexão TTS
                # ociosa. Presets são locais; abre a síntese somente quando
                # existe texto da resposta para enviar ao provedor de voz.
                first_text = await text_queue.get()
                if first_text is None:
                    return
                async with aclosing(self.voice.stream(text_stream(first_text))) as voice_stream:
                    async for audio in voice_stream:
                        if audio:
                            turn.metrics.mark("tts_first_audio")
                            turn.ready.set()
                        for offset in range(0, len(audio), 4800):
                            await audio_queue.put(audio[offset:offset + 4800])
            finally:
                # Cancelamento não espera espaço em uma fila cujo consumidor já saiu.
                if not asyncio.current_task().cancelling():
                    await audio_queue.put(None)

        producer = asyncio.create_task(synthesize())
        try:
            first = await audio_queue.get()
            if first is None:
                await producer
                return
            async def chunks():
                yield first
                while True:
                    item = await audio_queue.get()
                    if item is None:
                        return
                    yield item
            def started():
                turn.metrics.mark("reply_started")
                self.publish("voice", id=turn.id, phase="playing")
            if turn.found_task is not None:
                await turn.found_task
            await self.output.play(turn, chunks(), started)
            await producer
            turn.metrics.mark("reply_drained")
            self.publish("voice", id=turn.id, phase="done")
        finally:
            producer.cancel()
            await asyncio.gather(producer, return_exceptions=True)

    async def _respond(self, turn):
        from reactions import IncrementalSpeechParser
        from answers import AnswerError
        from tts import VoiceError, has_research_sources
        from audio_host import AudioHostError
        parser = IncrementalSpeechParser()
        text_queue = asyncio.Queue(maxsize=64)
        speak = filler = None
        outcome = "done"
        farewell_kind = "incomplete" if turn.clarify else "answered"
        llm_started = time.monotonic()
        decides_intent = getattr(self.answers, "supports_response_intent", False) is True
        if not decides_intent and not turn.clarify:
            turn.waiting_allowed.set()
        self.publish("answer", id=turn.id, phase="generating")
        if self.voice:
            self.publish("voice", id=turn.id, phase="generating")
            speak = asyncio.create_task(self._speak(turn, text_queue))
            turn.audio_tasks.add(speak)
            if self.bank and not turn.clarify:
                filler = asyncio.create_task(self._filler(turn))
                turn.audio_tasks.add(filler)
        async def send_text(item):
            if not speak or turn.suppressed or speak.done():
                return
            put = asyncio.create_task(text_queue.put(item))
            try:
                await asyncio.wait((put, speak), return_when=asyncio.FIRST_COMPLETED)
            finally:
                if not put.done():
                    put.cancel()
                await asyncio.gather(put, return_exceptions=True)

        try:
            context = {"conversation_id": turn.conversation_id} if turn.conversation_id else {}
            if getattr(self.answers, 'supports_people_context', False) is True:
                context['speaker'] = turn.speaker
            if decides_intent:
                def decided(intent):
                    nonlocal farewell_kind
                    if intent == "clarify":
                        farewell_kind = "incomplete"
                        turn.clarify = True
                    elif intent in ("answer", "tool"):
                        farewell_kind = "answered"
                        if not turn.clarify:
                            turn.waiting_allowed.set()
                context["on_intent"] = decided
            if turn.clarify:
                context["clarify"] = True
            async with aclosing(self.answers.stream(turn.question, turn.history, **context)) as answer_stream:
                async for delta in answer_stream:
                    if isinstance(delta, dict):
                        if delta.get("event") == "notice":
                            self.publish("notice", id=turn.id, message=delta.get("message", ""), error=delta.get("error", False))
                            continue
                        phase = delta.get("phase")
                        if delta.get("event") in ("weather", "calendar", "ntfy") and phase in ("searching", "done", "error"):
                            turn.research_failed = phase == "error"
                            turn.metrics.mark(delta["event"] + "_" + phase)
                            self.publish(delta["event"], id=turn.id, phase=phase,
                                         message=delta.get("message", ""), data=delta.get("data"))
                            continue
                        if delta.get("event") != "research" or phase not in ("searching", "done", "error"):
                            raise AnswerError("O Gemini retornou um evento de pesquisa inválido.")
                        if delta.get("tool") == "play_tv":
                            turn.research_failed = phase == "error"
                            turn.metrics.mark("play_tv_" + phase)
                            self.publish("research", id=turn.id, tool="play_tv", phase=phase,
                                         query=delta.get("query", ""), message=delta.get("message", ""), sources=[])
                            continue
                        turn.research_failed = phase == "error"
                        turn.research_started.set()
                        if (phase == "done" and has_research_sources(delta.get("sources"))
                                and not turn.research_found.is_set()):
                            turn.research_found.set()
                            if self.voice and self.bank and not turn.suppressed and not turn.cancelled:
                                turn.found_task = asyncio.create_task(self._announce_research_found(turn))
                                turn.audio_tasks.add(turn.found_task)
                        turn.metrics.mark("research_" + phase)
                        self.publish("research", id=turn.id, phase=phase,
                                     query=delta.get("query", ""), message=delta.get("message", ""),
                                     sources=delta.get("sources", []))
                        continue
                    turn.metrics.mark("llm_first_token")
                    visible, speech = parser.feed(delta)
                    turn.text += visible
                    if visible:
                        self.publish("answer", id=turn.id, phase="generating", text=turn.text)
                    if speech:
                        await send_text(speech)
            visible, speech = parser.finish()
            turn.text += visible
            if not turn.text.strip():
                raise AnswerError("O Gemini não retornou texto para responder.")
            # O prazo termina no texto completo, antes de aguardar o áudio/TTS.
            turn.fast_text = time.monotonic() - llm_started < FAST_TEXT_SECONDS
            if turn.fast_text and filler and not filler.done() and not turn.preset_committed:
                filler.cancel()
            if speech:
                await send_text(speech)
            await send_text(None)
            turn.metrics.mark("llm_done")
            self.publish("answer", id=turn.id, phase="done", text=turn.text)
            if speak:
                try:
                    await speak
                except asyncio.CancelledError:
                    if not turn.suppressed:
                        raise
                except Exception as error:
                    outcome = "voice_error"
                    self.publish("voice", id=turn.id, phase="error",
                                 message=str(error) if isinstance(error, (VoiceError, AudioHostError)) else
                                 "Não foi possível concluir a voz. A resposta escrita continua disponível.")
            turn.ready.set()
            if filler and not filler.done() and not turn.preset_committed:
                filler.cancel()
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except Exception as error:
            outcome = "answer_error"
            self.publish("answer", id=turn.id, phase="error", text=turn.text,
                         message=str(error) if isinstance(error, AnswerError) else
                         "Não foi possível concluir a resposta. Tente outra ativação.")
            self.publish("voice", id=turn.id, phase="cancelled")
        finally:
            turn.response_finished = True
            for task in turn.audio_tasks:
                # Um erro de rede não corta o preset já entregue ao player.
                # Nova ativação, Espaço e shutdown continuam cancelando-o.
                if (task is filler and turn.preset_committed and outcome != "cancelled"
                        and not turn.cancelled and not turn.suppressed):
                    continue
                if not task.done():
                    task.cancel()
            await asyncio.gather(*turn.audio_tasks, return_exceptions=True)
            if outcome in ("answer_error", "voice_error"):
                await self._error_notice(turn)
            turn.metrics.finish(outcome)
            if not turn.cancelled and outcome != "cancelled":
                self.publish("_response_complete", id=turn.id, outcome=outcome,
                             farewell_kind=None if turn.research_failed else farewell_kind)

    async def _error_notice(self, turn):
        if not self.voice or not self.error_clip or turn.cancelled or turn.suppressed:
            return
        clip = self.error_clip
        try:
            with wave.open(str(clip["path"]), "rb") as reader:
                pcm = reader.readframes(reader.getnframes())
            def started():
                self.publish("error_notice", id=turn.id, playing=True)
            task = asyncio.create_task(self.output.play(turn, pcm_chunks(pcm), started))
            turn.audio_tasks.add(task)
            try:
                await task
            except asyncio.CancelledError:
                if not turn.suppressed:
                    raise
        except asyncio.CancelledError:
            raise
        except Exception:
            self.publish("notice", message="Não foi possível tocar o aviso de erro.", error=False)
        finally:
            self.publish("error_notice", id=turn.id, playing=False)

    def notify_error(self, turn):
        """Falha de transcrição: aviso sem chamar LLM ou alterar o histórico."""
        def schedule():
            self._cancel()
            self.current = turn
            self.task = asyncio.create_task(self._error_notice(turn))
        self.loop.call_soon_threadsafe(schedule)

    def farewell(self, turn_id, valid, kind="answered"):
        """Fecha somente a janela de continuação, sem criar resposta ou contexto."""
        async def play():
            if not self.voice or not self.bank or not valid():
                return
            clip = self.bank.farewell_clip(kind)
            if clip is None:
                return
            turn = Turn(turn_id, "", [], Metrics(turn_id, "/dev/null"))
            try:
                with wave.open(str(clip["path"]), "rb") as reader:
                    pcm = reader.readframes(reader.getnframes())
                def started():
                    self.bank.played(clip)
                    self.publish("farewell_started", id=turn_id, message=clip["label"])
                if await self.output.play(turn, pcm_chunks(pcm), started, skip=lambda: not valid()):
                    if valid():
                        self.publish("voice", id=turn_id, phase="done")
            except asyncio.CancelledError:
                raise
            except Exception:
                if valid():
                    self.publish("voice", id=turn_id, phase="error",
                                 message="Não foi possível tocar a despedida.")
        def schedule():
            task = asyncio.create_task(play())
            self.chime_tasks.add(task)
            task.add_done_callback(self.chime_tasks.discard)
        self.loop.call_soon_threadsafe(schedule)

    def attention(self, turn_id, reason, valid):
        """Fala curta em full duplex; retoma silêncio se o usuário voltar a falar."""
        from transcription import ATTENTION_INTERVAL_S
        async def play():
            if (not self.voice or not self.bank or not self.output.host.supports_barge_in
                    or self.output.lock.locked() or not valid()
                    or time.monotonic() - self.last_chime < ATTENTION_INTERVAL_S):
                return
            clip = self.bank.listening_clip()
            if clip is None:
                return
            turn = Turn(turn_id, "", [], Metrics(turn_id, "/dev/null"))
            playback = None
            try:
                with wave.open(str(clip["path"]), "rb") as reader:
                    pcm = reader.readframes(reader.getnframes())
                def started():
                    self.last_chime = time.monotonic()
                    self.bank.played(clip)
                    self.publish("chime_played", id=turn_id, reason=f"{clip['label']} · {reason}")
                playback = asyncio.create_task(self.output.play(
                    turn, pcm_chunks(pcm), started, skip=lambda: not valid()))
                while not playback.done():
                    if not valid():
                        playback.cancel()
                        break
                    await asyncio.sleep(.02)
                await playback
            except asyncio.CancelledError:
                raise
            except Exception:
                self.publish("notice", message="Aviso de atenção indisponível; continuo ouvindo.", error=False)
            finally:
                if playback:
                    playback.cancel()
                    await asyncio.gather(playback, return_exceptions=True)
        def schedule():
            task = asyncio.create_task(play())
            self.chime_tasks.add(task)
            task.add_done_callback(self.chime_tasks.discard)
        self.loop.call_soon_threadsafe(schedule)

    def chime(self, turn_id, reason, valid):
        async def play():
            from notification import chime_pcm
            now = time.monotonic()
            if now - self.last_chime < 3.5 or self.output.lock.locked() or not valid():
                return
            self.last_chime = now
            turn = Turn(turn_id, "", [], Metrics(turn_id, "/dev/null"))
            def started():
                if valid():
                    self.publish("chime_played", id=turn_id, reason=reason)
            try:
                await self.output.play(turn, pcm_chunks(chime_pcm(24000)), started,
                                       skip=lambda: not valid(), meter=False)
            except Exception:
                self.publish("notice", message="Não foi possível tocar o aviso sonoro.", error=False)
        def schedule():
            task = asyncio.create_task(play())
            self.chime_tasks.add(task)
            task.add_done_callback(self.chime_tasks.discard)
        self.loop.call_soon_threadsafe(schedule)

    def close(self):
        async def shutdown():
            self._cancel()
            pending = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            await self.output.close()
            for provider in (self.answers, self.voice):
                if provider is not None:
                    await provider.aclose()
        future = asyncio.run_coroutine_threadsafe(shutdown(), self.loop)
        try:
            future.result(timeout=5)
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(timeout=1)


class Conversation:
    def __init__(self, emit, host, speech_api, answers=None, voice=None, bank=None,
                 config=None, clock=time.monotonic, transcriber_factory=None, onset=None,
                 speaker_api=None, memory=None):
        from transcription import CommandTranscriber
        from conversation_memory import from_config
        self.emit, self.host, self.clock = emit, host, clock
        self.config = config or load_config()
        self.results = queue.Queue(maxsize=512)
        self.memory = memory if memory is not None else from_config(self.config)
        self.memory_token = None
        self.last_context = None
        self.id = self.sequence = 0
        self.speaker_state = {'phase': 'idle', 'speaker_id': ''}
        self.question = self.answer = ""
        self.response_active = False
        self.remembered = False
        self.voice_cancelled = False
        self.accept_results = True
        self.rearm_pending = False
        self.metrics = None
        self.followup_deadline = None
        self.farewell_eligible = False
        self.farewell_kind = "answered"
        self.last_window = None
        self.last_voice_ms = 0
        self.onset = onset or SpeechOnset()
        if transcriber_factory:
            self.transcriber = transcriber_factory(speech_api, self._transcription, smart_turn=True)
        else:
            self.transcriber = CommandTranscriber(
                speech_api, self._transcription, smart_turn=True, listening_feedback=True,
                hesitation_ms=self.config.get("hesitation_seconds", 8) * 1000)
        self.runtime = ResponseRuntime(host, answers, voice, bank, self._publish,
                                       self.config["audio_queue_chunks"])
        self.speakers = None
        if speaker_api is not None:
            from speakers import SpeakerWorker
            self.speakers = SpeakerWorker(speaker_api, self._publish)
            self.transcriber.audio_ready = self.speakers.start
        self.answers_enabled = answers is not None
        self.voice_enabled = voice is not None
        self.stopped = False
        self._context_event()

    @property
    def history(self):
        return self.memory.records

    def _context_event(self):
        self.memory.expire()
        remaining = self.memory.remaining_seconds
        state = (self.memory.session_id, math.ceil(remaining / 60), len(self.history), self.memory.issue)
        if state != self.last_context:
            self.last_context = state
            self.emit("context", session_id=self.memory.session_id, remaining_seconds=remaining,
                      turns=len(self.history), active=remaining > 0, message=self.memory.issue)

    def _publish(self, event, **fields):
        if event == 'speaker' and fields.get('id') == self.id:
            self.speaker_state.update(phase=fields.get('phase', 'idle'), speaker_id=fields.get('speaker_id', ''))
        # Deltas máximos do LLM são limitados a 512 tokens. O poll é contínuo.
        try:
            self.results.put((event, fields), timeout=.5)
        except queue.Full:
            self.runtime.cancel()

    @property
    def busy(self):
        return self.transcriber.busy

    @property
    def suppress_wake(self):
        return self.busy or (self.runtime.output.active_turn is not None and not self.host.supports_barge_in)

    def _remember(self, interrupted=False):
        if not self.question or self.memory_token is None or not self.answer.strip():
            return
        text = self.answer
        if interrupted or self.voice_cancelled:
            text += "\n(Resposta interrompida; não presuma que foi ouvida inteira.)"
        if text:
            self.remembered = self.memory.update(self.memory_token, text)

    def wake(self, after_frame, trigger="wake"):
        if self.stopped or self.host.waiting:
            return False
        if self.response_active:
            self._remember(interrupted=True)
        self.runtime.cancel()
        if self.speakers:
            self.speakers.cancel()
        self.transcriber.close()
        if self.metrics:
            self.metrics.finish("interrupted")
        self._context_event()
        self.followup_deadline = None
        self.farewell_eligible = False
        self.id += 1
        self.speaker_state = {'phase': 'idle', 'speaker_id': ''}
        self.question = self.answer = ""
        self.memory_token = None
        self.remembered = self.response_active = False
        self.voice_cancelled = False
        self.accept_results = True
        self.rearm_pending = False
        self.last_voice_ms = 0
        self.metrics = Metrics(self.id, self.config["metrics_file"], self.clock)
        self.metrics.mark("capture_started")
        self.emit("turn_started", id=self.id, trigger=trigger)
        self._window_event()
        return self.transcriber.start(self.id, after_frame)

    def _transcription(self, event, **fields):
        if fields.get("id") != self.id:
            return
        if event == 'speaker':
            self.speaker_state.update(phase=fields.get('phase', 'idle'), speaker_id=fields.get('speaker_id', ''))
        if event == "listening_feedback":
            request_id, revision = self.id, fields["revision"]
            def valid():
                capture = self.transcriber.capture
                return (self.id == request_id and not self.voice_cancelled
                        and capture is not None and not capture.done
                        and capture.voice_revision == revision and not capture.candidate_ms)
            self.runtime.attention(request_id, fields["reason"], valid)
            return
        if event != "transcription":
            self.emit(event, **fields)
            return
        phase = fields.get("phase")
        if phase == "done":
            if self.memory_token is not None:
                return  # Um final repetido do mesmo turno não cria outra pergunta.
            # Repetir a ativação na janela de continuação não contamina o pedido.
            original = fields.get("text", "").strip()
            text = re.sub(r"^xupon[ ,:;]*escu(?:l)?ta[ ,:;.!?]*", "", original, flags=re.IGNORECASE).strip()
            fields["text"] = text
            if original and not text:
                # _complete() ainda vai fechar a captura após este callback.
                # Reinicia no próximo poll para conceder a espera inicial inteira.
                self.metrics.finish("wake_repeated")
                self.rearm_pending = True
                return
        self.emit(event, **fields)
        if phase == "transcribing" and self.metrics:
            self.metrics.mark("turn_end")
        elif phase == "done":
            self.metrics.mark("stt_final")
            self.question = fields.get("text", "")
            history = []
            if self.question:
                self.memory_token, history = self.memory.begin(self.question)
                self._context_event()
                from conversation_memory import requests_new_conversation
                if requests_new_conversation(self.question):
                    self.emit("context_reset", session_id=self.memory.session_id)
            if self.question and self.answers_enabled:
                from transcription import unfinished_thought
                # O STT pode corrigir o parcial apenas no resultado final, ou
                # a captura atingir outro limite antes da janela de hesitação.
                # Decida antes de agendar qualquer fala comum de espera.
                clarify = (fields.get("endpoint_reason") == "hesitation"
                           or unfinished_thought(self.question))
                self.response_active = True
                self.runtime.start(Turn(self.id, self.question, history, self.metrics,
                                        conversation_id=self.memory.session_id,
                                        speaker=self.speaker_state,
                                        clarify=clarify))
            else:
                self.metrics.finish("empty" if not self.question else "transcription_only")
                self._end_listening()
        elif phase == "error":
            self.metrics.finish("transcription_error")
            self._end_listening()
            if self.voice_enabled and not self.voice_cancelled:
                self.runtime.notify_error(Turn(self.id, "", [], self.metrics))

    def feed(self, sequence, pcm):
        self.sequence = sequence
        self.transcriber.feed(sequence, pcm)
        capture = self.transcriber.capture
        if capture is not None and capture.last_voice_ms > self.last_voice_ms:
            self.last_voice_ms = capture.last_voice_ms
            self.metrics.mark("last_user_speech", replace=True)
        if (self.followup_deadline is not None and self.clock() >= self.followup_deadline
                and not self.onset.candidate_ms):
            self._expire_followup()
        if self.followup_deadline is not None and self.onset.feed(pcm):
            self.wake(max(0, sequence - 4), trigger="followup")

    def _window_event(self):
        remaining = max(0, math.ceil(self.followup_deadline - self.clock())) if self.followup_deadline else 0
        if remaining != self.last_window:
            self.last_window = remaining
            self.emit("conversation", id=self.id, remaining_seconds=remaining)

    def _end_listening(self):
        # A janela para falar sem wake word é independente do prazo do contexto.
        self.followup_deadline = None
        self.farewell_eligible = False
        self.onset.reset()
        self._window_event()

    def _expire_followup(self):
        if (self.followup_deadline is None or self.clock() < self.followup_deadline
                or self.onset.candidate_ms):
            return
        eligible = self.farewell_eligible
        kind = self.farewell_kind
        request_id = self.id
        self._end_listening()
        def valid():
            return (self.id == request_id and self.followup_deadline is None
                    and not self.busy and not self.response_active and not self.voice_cancelled
                    and not self.stopped and self.accept_results and not self.host.waiting)
        if eligible and valid():
            self.runtime.farewell(request_id, valid, kind=kind)

    def poll(self):
        self.transcriber.poll()
        if self.speakers:
            self.speakers.poll()
        if self.rearm_pending:
            self.rearm_pending = False
            self.wake(self.sequence)
        for _ in range(512):
            try:
                event, fields = self.results.get_nowait()
            except queue.Empty:
                break
            if event == "_device_changed":
                # O loop de captura também observa generation para limpar reamostragem.
                continue
            if not self.accept_results or fields.get("id", self.id) != self.id:
                continue
            if event == "_response_complete":
                self.response_active = False
                self._remember(interrupted=fields["outcome"] == "answer_error")
                if fields["outcome"] != "answer_error":
                    self.onset.reset()
                    self.followup_deadline = self.clock() + self.config["followup_seconds"]
                    self.farewell_kind = fields.get("farewell_kind", "answered")
                    self.farewell_eligible = (self.voice_enabled and fields["outcome"] == "done"
                                              and self.farewell_kind in ("answered", "incomplete"))
                else:
                    self._end_listening()
            else:
                if event == "answer":
                    self.answer = fields.get("text", self.answer)
                    if fields.get("phase") == "done":
                        self._remember()
                self.emit(event, **fields)
        if self.followup_deadline and self.clock() >= self.followup_deadline:
            if not self.onset.candidate_ms:
                self._expire_followup()
        self._window_event()
        self._context_event()

    def stop_voice(self):
        self.voice_cancelled = True
        self.runtime.stop_voice()
        if self.response_active:
            self._remember(interrupted=True)

    def chime(self, request_id, reason):
        def valid():
            capture = self.transcriber.capture
            return request_id == self.id and capture is not None and not capture.done
        self.runtime.chime(request_id, reason, valid)

    def input_lost(self):
        self.accept_results = False
        self.rearm_pending = False
        if self.metrics:
            self.metrics.finish("input_lost")
        self.runtime.cancel()
        if self.speakers:
            self.speakers.cancel()
            self.emit("speaker", id=self.id, phase="idle", speaker_id="", message="")
        if self.response_active:
            self._remember(interrupted=True)
            self.emit("answer", id=self.id, phase="error", text=self.answer,
                      message="Resposta interrompida pela troca de áudio. Diga a palavra novamente após reconectar.")
        self.response_active = False
        self.transcriber.input_lost()
        self._end_listening()
        self.emit("voice", id=self.id, phase="cancelled")

    def close(self):
        if self.stopped:
            return
        self.stopped = True
        # Uma falha no áudio/rede não pode impedir a gravação final do histórico.
        with ExitStack() as cleanup:
            close_api = getattr(self.transcriber.api, "close", None)
            if close_api:
                cleanup.callback(close_api)
            cleanup.callback(self.memory.close)
            cleanup.callback(self.runtime.close)
            if self.speakers:
                cleanup.callback(self.speakers.close)
            cleanup.callback(self.transcriber.shutdown)
            if self.response_active:
                self._remember(interrupted=True)
