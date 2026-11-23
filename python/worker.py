"""Ponte local de áudio/openWakeWord. stdout é exclusivamente JSON Lines."""

import argparse
import contextlib
import json
from pathlib import Path
import queue
import re
import sys
import threading
import traceback

SAMPLE_RATE = 16_000
FRAME_SIZE = 1_280  # 80 ms, tamanho recomendado pelo openWakeWord.
_EMIT_LOCK = threading.Lock()


def emit(event, **fields):
    with _EMIT_LOCK:
        print(json.dumps({"event": event, **fields}, ensure_ascii=False, allow_nan=False), flush=True)


class VoiceCleaner:
    """Supressão contínua de ruído; sem AGC, noise gate ou corte de fonemas."""

    HOP = 160  # 10 ms a 16 kHz; atraso de um bloco do overlap-add do SpeexDSP.

    def __init__(self):
        self.state = None
        import ctypes as ct
        from ctypes.util import find_library
        import numpy as np
        from scipy.signal import butter

        self.ct = ct
        candidates = [
            find_library("speexdsp"), "libspeexdsp.so.1", "libspeexdsp.dylib", "libspeexdsp-1.dll",
            str(Path(".runtime/audio/root/usr/lib/x86_64-linux-gnu/libspeexdsp.so.1").resolve()),
        ]
        self.lib = None
        for candidate in candidates:
            if candidate:
                try:
                    self.lib = ct.CDLL(candidate)
                    break
                except OSError:
                    continue
        if self.lib is None:
            raise RuntimeError("Falta libspeexdsp1 para reduzir ruído. No WSL execute bash scripts/setup-audio-wsl.sh; --raw-audio permite comparar o áudio bruto.")
        self.lib.speex_preprocess_state_init.argtypes = [ct.c_int, ct.c_int]
        self.lib.speex_preprocess_state_init.restype = ct.c_void_p
        self.lib.speex_preprocess_run.argtypes = [ct.c_void_p, ct.POINTER(ct.c_int16)]
        self.lib.speex_preprocess_run.restype = ct.c_int
        self.lib.speex_preprocess_ctl.argtypes = [ct.c_void_p, ct.c_int, ct.c_void_p]
        self.lib.speex_preprocess_ctl.restype = ct.c_int
        self.lib.speex_preprocess_state_destroy.argtypes = [ct.c_void_p]
        self.lib.speex_preprocess_state_destroy.restype = None
        self.state = self.lib.speex_preprocess_state_init(self.HOP, SAMPLE_RATE)
        if not self.state:
            raise RuntimeError("Não foi possível iniciar a redução de ruído")
        try:
            # speex_preprocess.h: DENOISE, AGC, NOISE_SUPPRESS (dB).
            # A decisão VAD retornada por preprocess_run não corta nenhum bloco.
            for request, value in ((0, 1), (2, 0), (18, -20)):
                argument = ct.c_int(value)
                if self.lib.speex_preprocess_ctl(self.state, request, ct.byref(argument)) != 0:
                    raise RuntimeError("Falha ao configurar a redução de ruído")
        except Exception:
            self.close()
            raise
        self.sos = butter(2, 70, btype="highpass", fs=SAMPLE_RATE, output="sos")
        self.zi = np.zeros((self.sos.shape[0], 2))
        self.pending = np.empty(0, dtype=np.int16)
        self.skip = self.HOP
        self.received = 0
        self.returned = 0

    def _run(self, pcm):
        import numpy as np
        from scipy.signal import sosfilt

        self.pending = np.concatenate((self.pending, pcm))
        result = []
        while self.pending.size >= self.HOP:
            block = self.pending[:self.HOP].astype(np.float64)
            self.pending = self.pending[self.HOP:]
            block, self.zi = sosfilt(self.sos, block, zi=self.zi)
            output = np.rint(np.clip(block, -32768, 32767)).astype(np.int16)
            self.lib.speex_preprocess_run(self.state, output.ctypes.data_as(self.ct.POINTER(self.ct.c_int16)))
            if self.skip:
                output = output[self.skip:]
                self.skip = 0
            result.append(output)
        return np.concatenate(result) if result else np.empty(0, dtype=np.int16)

    def push(self, pcm):
        if self.state is None:
            raise RuntimeError("O tratamento de áudio já foi finalizado")
        self.received += len(pcm)
        output = self._run(pcm)
        self.returned += len(output)
        return output

    def finish(self):
        import numpy as np

        if self.state is None:
            return np.empty(0, dtype=np.int16)
        try:
            # Completa o último bloco e recupera o atraso, mantendo a duração exata.
            padding = (-len(self.pending)) % self.HOP + self.HOP
            return self._run(np.zeros(padding, dtype=np.int16))[:self.received - self.returned]
        finally:
            self.close()

    def close(self):
        if self.state is not None:
            self.lib.speex_preprocess_state_destroy(self.state)
            self.state = None

    def __del__(self):
        self.close()


class AudioFrames:
    """Mantém o estado da reamostragem e entrega PCM mono int16 de 80 ms."""

    def __init__(self, sample_rate, clean_audio=False):
        import numpy as np
        import soxr

        self.pending = np.empty(0, dtype=np.float32)
        self.clean_pending = np.empty(0, dtype=np.int16)
        self.cleaner = VoiceCleaner() if clean_audio else None
        self.resampler = (
            soxr.ResampleStream(sample_rate, SAMPLE_RATE, 1, dtype="float32", quality="HQ")
            if sample_rate != SAMPLE_RATE else None
        )

    def push(self, samples):
        import numpy as np

        mono = samples.mean(axis=1, dtype=np.float32) if samples.ndim == 2 else samples
        mono = np.asarray(mono, dtype=np.float32)
        if not np.isfinite(mono).all():
            raise ValueError("O microfone retornou amostras inválidas")
        if self.resampler is not None:
            mono = self.resampler.resample_chunk(mono)
        self.pending = np.concatenate((self.pending, mono))
        while self.pending.size >= FRAME_SIZE:
            chunk = self.pending[:FRAME_SIZE]
            self.pending = self.pending[FRAME_SIZE:]
            pcm = np.rint(np.clip(chunk, -1.0, 1.0) * 32767).astype(np.int16)
            if self.cleaner is None:
                yield pcm
            else:
                self.clean_pending = np.concatenate((self.clean_pending, self.cleaner.push(pcm)))
                while self.clean_pending.size >= FRAME_SIZE:
                    yield self.clean_pending[:FRAME_SIZE].copy()
                    self.clean_pending = self.clean_pending[FRAME_SIZE:]

    def finish(self):
        """Preserva o final da fala, inclusive o atraso do reamostrador."""
        import numpy as np

        if self.resampler is not None:
            tail = self.resampler.resample_chunk(np.empty(0, dtype=np.float32), last=True)
            self.pending = np.concatenate((self.pending, tail))
        result = np.rint(np.clip(self.pending, -1.0, 1.0) * 32767).astype(np.int16)
        self.pending = np.empty(0, dtype=np.float32)
        if self.cleaner is not None:
            result = np.concatenate((self.clean_pending, self.cleaner.push(result), self.cleaner.finish()))
            self.clean_pending = np.empty(0, dtype=np.int16)
        return result

    def close(self):
        if self.cleaner is not None:
            self.cleaner.close()


def load_model(path):
    if not path.is_file():
        return None, f"Modelo ausente: {path}. Treine a palavra no openWakeWord e exporte ONNX."
    if path.suffix.lower() != ".onnx":
        return None, "Use um modelo openWakeWord no formato .onnx."
    shared = path.parent
    missing = [name for name in ("melspectrogram.onnx", "embedding_model.onnx") if not (shared / name).is_file()]
    if missing:
        return None, f"Faltam modelos de áudio em {shared}: {', '.join(missing)}. Execute scripts/download-models.py --output {shared}"
    try:
        with contextlib.redirect_stdout(sys.stderr):
            from openwakeword.model import Model

            model = Model(
                wakeword_models=[str(path.resolve())],
                inference_framework="onnx",
                melspec_model_path=str((shared / "melspectrogram.onnx").resolve()),
                embedding_model_path=str((shared / "embedding_model.onnx").resolve()),
            )
        # Um classificador binário é necessário para esta interface de uma palavra.
        if len(model.models) != 1 or next(iter(model.model_outputs.values())) != 1:
            return None, "O modelo deve ser um classificador openWakeWord binário de uma palavra."
        return model, None
    except Exception as error:
        traceback.print_exc(file=sys.stderr)
        return None, f"Falha ao carregar modelo: {error}. Consulte logs/worker.log."


def predict_frame(model, frame):
    import numpy as np

    normalized = frame.astype(np.float32) / 32768.0
    level_db = max(-90.0, 20.0 * float(np.log10(max(float(np.sqrt(np.mean(normalized ** 2))), 1e-9))))
    score = None
    if model is not None:
        with contextlib.redirect_stdout(sys.stderr):
            predictions = model.predict(frame)
        if len(predictions) != 1:
            raise ValueError("Esperado um único score do classificador de palavra")
        score = float(next(iter(predictions.values())))
        if not np.isfinite(score) or not 0.0 <= score <= 1.0:
            raise ValueError("O modelo retornou um score inválido")
    return level_db, score


class LegacyConversationMemory:
    """Vincula os IDs transitórios do worker aos turnos persistidos em disco."""

    def __init__(self, memory, publish):
        self.memory, self.publish = memory, publish
        self.request_id = None
        self.token = None
        self.answer = ""
        self.generating = self.interrupted = False
        self.last_status = None

    def activate(self, request_id, interrupted=False):
        if self.request_id is not None and request_id <= self.request_id:
            return False
        if self.generating or interrupted:
            self.interrupt()
        self.request_id, self.token = request_id, None
        self.answer = ""
        self.generating = self.interrupted = False
        return True

    def begin(self, request_id, question):
        if request_id != self.request_id or self.token is not None or not question.strip():
            return None
        self.token, history = self.memory.begin(question.strip())
        self.poll()
        from conversation_memory import requests_new_conversation
        if requests_new_conversation(question):
            self.publish("context_reset", session_id=self.memory.session_id)
        return history

    def accepts(self, request_id):
        return self.token is not None and request_id == self.request_id

    def _remember(self):
        if self.token is None or not self.answer:
            return
        text = self.answer
        if self.interrupted:
            text += "\n(Resposta interrompida; não presuma que foi ouvida inteira.)"
        self.memory.update(self.token, text)

    def record(self, request_id, phase, text=""):
        if not self.accepts(request_id):
            return False
        from reactions import prepare_speech
        if text:
            self.answer, _ = prepare_speech(text)
        self.generating = phase == "generating"
        if phase in ("done", "error"):
            self._remember()
        return True

    def interrupt(self, discard=False, mark=True):
        if mark:
            self.interrupted = True
        self._remember()
        if discard:
            self.token = None
            self.generating = False

    def poll(self):
        self.memory.expire()
        remaining = self.memory.remaining_seconds
        issue = self.memory.issue
        signature = (self.memory.session_id, (remaining + 59) // 60, len(self.memory.records), issue)
        if signature != self.last_status:
            self.last_status = signature
            self.publish("context", session_id=self.memory.session_id or "",
                         remaining_seconds=remaining, turns=len(self.memory.records),
                         active=remaining > 0, message=issue)

    def close(self):
        if self.generating:
            self.interrupt(discard=True)
        self.memory.close()


class UnavailableResearch:
    """Configuração opcional inválida não impede microfone, conversa ou voz."""

    def __init__(self, message):
        self.issue = message

    async def search(self, query, conversation_id=None):
        from opencode_research import ResearchError
        raise ResearchError(self.issue)

    def close(self):
        pass

    async def aclose(self):
        pass


def start_research():
    from opencode_research import OpenCodeResearch, ResearchError
    research = None
    try:
        research = OpenCodeResearch()
        if not research.enabled:
            return None
        research.start()
        return research
    except Exception as error:
        if research:
            with contextlib.suppress(Exception):
                research.close()
        message = (str(error) if isinstance(error, ResearchError) else
                   "Não foi possível preparar a pesquisa. Confira config/research.json e o OpenCode.")
        return UnavailableResearch(message)


def start_play_tv():
    from opencode_play_tv import OpenCodePlayTV
    from opencode_research import ResearchError
    from play_tv import PlayTVError
    try:
        service = OpenCodePlayTV()
        return service if service.enabled else None
    except Exception as error:
        message = str(error) if isinstance(error, (PlayTVError, ResearchError)) else "Não foi possível preparar Play TV. Confira config/play-tv.json."
        emit("notice", message=message, error=True)
        return None


def listen_legacy(args):
    with contextlib.ExitStack() as lifecycle:
        if not args.no_answer and not args.no_transcription:
            from calendar_reminders import ReminderWorker
            lifecycle.callback(ReminderWorker(emit).close)
        return _listen_legacy(args, lifecycle)


def _listen_legacy(args, lifecycle):
    from contextlib import closing, nullcontext
    from microphone import Microphone
    from reactions import prepare_speech

    model, issue = load_model(args.model)
    transcriber = None
    api = None
    answers = None
    voice = None
    speakers = None
    context = None
    speaker_states = {}

    def publish_speaker(event, **fields):
        state = speaker_states.setdefault(fields['id'], {'phase': 'idle', 'speaker_id': ''})
        state.update(phase=fields.get('phase', 'idle'), speaker_id=fields.get('speaker_id', ''))
        emit(event, **fields)

    def publish_answer(event, **fields):
        speech_text = fields.get("text", "")
        if event == "answer" and context:
            if not context.record(fields["id"], fields.get("phase"), speech_text):
                return
        if event == "answer" and fields.get("phase") == "done":
            fields["text"], _ = prepare_speech(speech_text)
        emit(event, **fields)
        if voice and event == "research" and fields.get("tool") != "play_tv":
            if fields.get("phase") == "done":
                voice.note_research(fields["id"], "done", sources=fields.get("sources"))
            else:
                voice.note_research(fields["id"], fields.get("phase"))
        if voice and event == "answer":
            if fields.get("phase") == "generating":
                voice.begin(fields["id"])
            elif fields.get("phase") == "done":
                if speech_text.strip():
                    voice.start(fields["id"], speech_text)
                else:
                    voice.cancel(notify=True)
            elif fields.get("phase") == "error":
                voice.cancel(notify=True)

    def publish_transcription(event, **fields):
        if event == 'speaker':
            publish_speaker(event, **fields)
            return
        if event == "transcription" and fields.get("phase") == "done":
            fields["text"] = re.sub(r"^xupon[ ,:;]*escu(?:l)?ta[ ,:;.!?]*", "",
                                    fields.get("text", "").strip(), flags=re.IGNORECASE).strip()
        emit(event, **fields)
        if context and event == "transcription" and fields.get("phase") == "done":
            history = context.begin(fields["id"], fields.get("text", ""))
            if answers and history is not None:
                answers.start(fields["id"], fields.get("text", ""), history=history,
                              conversation_id=context.memory.session_id,
                              speaker=speaker_states.setdefault(fields['id'], {'phase': 'idle', 'speaker_id': ''}))

    if not args.no_transcription:
        try:
            from transcription import CommandTranscriber
            from eleven_stt import ElevenSpeech
            from speakers import SpeakerIdentifier, SpeakerWorker
            from conversation_memory import from_config
            from pipeline import load_config
            context = LegacyConversationMemory(from_config(load_config()), emit)
            api = ElevenSpeech()
            speakers = SpeakerWorker(SpeakerIdentifier(), publish_speaker)
            transcriber = CommandTranscriber(api, publish_transcription, audio_ready=speakers.start)
            if not args.no_answer:
                from answers import AnswerWorker, GoogleAnswers
                from weather import OpenMeteo
                from calendar_service import CalendarService
                research = start_research()
                play_tv = start_play_tv()
                if research:
                    lifecycle.callback(research.close)
                if play_tv:
                    lifecycle.callback(play_tv.close)
                answer_api = GoogleAnswers(args.cloud_project, voice_enabled=not args.no_voice,
                                           research=research, play_tv=play_tv, weather=OpenMeteo(), calendar=CalendarService())
                answers = AnswerWorker(answer_api, publish_answer)
                if not args.no_voice:
                    from tts import ElevenLabsVoice, VoiceWorker
                    from waiting_audio import load_bank
                    voice = VoiceWorker(ElevenLabsVoice(), emit, args.playback_backend,
                                        waiting_bank=load_bank())
            emit("speech_ready", provider=api.provider, model=api.model,
                 project=answer_api.project if answers else None, issue=None)
        except Exception as error:
            emit("speech_ready", provider="ElevenLabs", project=None, issue=str(error))
    commands = queue.Queue(maxsize=32)
    from calendar_service import CalendarBrowser
    calendar_browser = CalendarBrowser(emit)
    lifecycle.callback(calendar_browser.close)
    from ntfy_settings import NtfySettingsWorker
    ntfy_settings = NtfySettingsWorker(emit)
    lifecycle.callback(ntfy_settings.close)

    def read_commands():
        for line in sys.stdin:
            try:
                command = json.loads(line)
                if not isinstance(command, dict):
                    raise ValueError("invalid command")
                if command.get("command") == "calendar_view":
                    calendar_browser.submit(command)
                    continue
                if command.get("command") == "ntfy_settings":
                    ntfy_settings.submit(command)
                    continue
                commands.put(command)
            except (ValueError, TypeError):
                commands.put({"command": "shutdown"})
                return
        commands.put({"command": "shutdown"})

    threading.Thread(target=read_commands, name="detector-commands", daemon=True).start()
    def microphone_status(recovering, message, device):
        emit("microphone_state", recovering=recovering, message=message, device=device)
        if recovering and transcriber:
            if context:
                context.interrupt(discard=True, mark=context.generating or bool(voice and voice.muted))
            transcriber.input_lost()
            if speakers:
                speakers.cancel()

    microphone = Microphone(args.device, microphone_status)
    frames = AudioFrames(microphone.sample_rate, clean_audio=args.denoise and not args.raw_audio)
    generation = 0

    from notification import NotificationSound
    notification = NotificationSound() if transcriber else None
    with (closing(context) if context else nullcontext()), (closing(voice) if voice else nullcontext()), (closing(answers) if answers else nullcontext()), (closing(speakers) if speakers else nullcontext()), (closing(notification) if notification else nullcontext()), (closing(api) if api else nullcontext()), (closing(transcriber) if transcriber else nullcontext()), closing(microphone):
        emit("ready", device=microphone.name, model_loaded=model is not None, model_issue=issue)
        try:
            sequence = 0
            was_muted = False
            while True:
                if context:
                    context.poll()
                if transcriber:
                    transcriber.poll()
                if speakers:
                    speakers.poll()
                if answers:
                    answers.poll()
                if voice:
                    voice.poll()
                if notification and (message := notification.poll_error()):
                    emit("notice", message=message, error=True)
                if notification and (played := notification.poll_played()) is not None:
                    emit("chime_played", **played)
                while not commands.empty():
                    command = commands.get_nowait()
                    if command.get("command") == "shutdown":
                        if voice:
                            voice.close()
                        emit("stopped")
                        return
                    if command.get("command") == "stop_speaking" and voice:
                        if context:
                            context.interrupt()
                        voice.cancel(notify=True)
                    if command.get("command") == "transcribe" and transcriber:
                        speaker_states.clear()
                        speaker_states[command['id']] = {'phase': 'idle', 'speaker_id': ''}
                        if context and not context.activate(command["id"], interrupted=bool(voice and voice.muted)):
                            continue
                        if speakers:
                            speakers.cancel()
                        if microphone.waiting:
                            emit("transcription", id=command["id"], phase="error",
                                 message="O microfone está reconectando. Tente novamente quando ficar ativo.")
                            continue
                        if voice:
                            voice.cancel()
                        if answers:
                            answers.cancel()
                        if transcriber.start(command["id"], command["after_frame"]) and model:
                            model.reset()
                    if (command.get("command") == "waiting_chime" and notification and transcriber
                            and command.get("id") == transcriber.request_id
                            and transcriber.capture is not None and not transcriber.capture.done):
                        notification.play({"id": command["id"], "reason": command["reason"]})
                samples = microphone.read()
                if samples is None:
                    continue
                if generation != microphone.generation:
                    frames.close()
                    frames = AudioFrames(microphone.sample_rate, clean_audio=args.denoise and not args.raw_audio)
                    generation = microphone.generation
                    if model:
                        model.reset()
                for frame in frames.push(samples):
                    sequence += 1
                    muted = bool(voice and voice.muted)
                    if was_muted and not muted and model:
                        model.reset()
                    was_muted = muted
                    active_model = None if muted or (transcriber and transcriber.busy) else model
                    level_db, score = predict_frame(active_model, frame)
                    emit("frame", level_db=level_db, score=score, sequence=sequence)
                    if transcriber:
                        transcriber.feed(sequence, frame.astype("<i2", copy=False).tobytes())
        finally:
            frames.close()


def listen(args):
    if args.pipeline == "legacy" or args.playback_backend == "pulse" or args.device is not None:
        return listen_legacy(args)
    from audio_host import AudioHost
    from pipeline import Conversation
    from waiting_audio import load_bank
    from streaming import GoogleStreamingAnswers, ElevenStreamingVoice
    from eleven_stt import ElevenSpeech
    from speakers import SpeakerIdentifier

    model, issue = load_model(args.model)
    commands = queue.Queue(maxsize=32)
    from calendar_service import CalendarBrowser
    calendar_browser = CalendarBrowser(emit)
    from ntfy_settings import NtfySettingsWorker
    ntfy_settings = NtfySettingsWorker(emit)
    def read_commands():
        for line in sys.stdin:
            try:
                command = json.loads(line)
                if not isinstance(command, dict):
                    break
                if command.get("command") == "calendar_view":
                    calendar_browser.submit(command)
                    continue
                if command.get("command") == "ntfy_settings":
                    ntfy_settings.submit(command)
                    continue
                commands.put(command)
            except (ValueError, TypeError):
                break
        commands.put({"command": "shutdown"})
    threading.Thread(target=read_commands, name="pipeline-commands", daemon=True).start()
    conversation = None
    api = None
    research = None
    play_tv = None
    frames = None
    reminders = None
    with AudioHost() as host:
        try:
            if not args.no_transcription:
                api = ElevenSpeech(smart_turn=True)
                research = None if args.no_answer else start_research()
                play_tv = None if args.no_answer else start_play_tv()
                answers = None if args.no_answer else GoogleStreamingAnswers(
                    args.cloud_project, voice_enabled=not args.no_voice, research=research, play_tv=play_tv)
                voice = None if args.no_answer or args.no_voice else ElevenStreamingVoice()
                conversation = Conversation(emit, host, api, answers, voice, load_bank() if voice else None,
                                            speaker_api=SpeakerIdentifier())
                if answers:
                    from calendar_reminders import ReminderWorker
                    reminders = ReminderWorker(emit)
                emit("speech_ready", provider=api.provider, model=api.model,
                     project=answers.project if answers else None, issue=None)
                if conversation.transcriber.turn_detector_issue:
                    emit("notice", message=conversation.transcriber.turn_detector_issue, error=False)
            emit("pipeline_ready", streaming=conversation is not None, barge_in=host.supports_barge_in,
                 output_device=host.output_name)
            emit("ready", device=host.name, model_loaded=model is not None, model_issue=issue)
            frames = AudioFrames(host.sample_rate, clean_audio=args.denoise and not args.raw_audio)
            generation = host.generation
            last_barge_in = host.supports_barge_in
            sequence = 0
            was_waiting = host.waiting
            stopping = False
            while not stopping:
                if conversation:
                    conversation.poll()
                while not commands.empty():
                    command = commands.get_nowait()
                    kind = command.get("command")
                    if kind == "shutdown":
                        stopping = True
                        break
                    if conversation:
                        if kind in ("wake", "transcribe"):
                            if conversation.wake(command["after_frame"]):
                                if model:
                                    model.reset()
                        elif kind == "stop_speaking":
                            conversation.stop_voice()
                        elif kind == "waiting_chime":
                            conversation.chime(command["id"], command["reason"])
                if stopping:
                    break
                samples = host.read()
                if host.supports_barge_in != last_barge_in:
                    last_barge_in = host.supports_barge_in
                    emit("pipeline_ready", streaming=conversation is not None,
                         barge_in=host.supports_barge_in, output_device=host.output_name)
                if host.waiting != was_waiting:
                    was_waiting = host.waiting
                    if was_waiting and conversation:
                        conversation.input_lost()
                    emit("microphone_state", recovering=was_waiting, device=host.name,
                         message="Reconectando aos dispositivos padrão do Windows…" if was_waiting else "")
                if generation != host.generation:
                    generation = host.generation
                    if conversation:
                        conversation.input_lost()
                    frames.close()
                    frames = AudioFrames(host.sample_rate, clean_audio=args.denoise and not args.raw_audio)
                    if model:
                        model.reset()
                    emit("pipeline_ready", streaming=conversation is not None,
                         barge_in=host.supports_barge_in, output_device=host.output_name)
                    emit("microphone_state", recovering=host.waiting, device=host.name,
                         message="Reconectando aos dispositivos padrão do Windows…" if host.waiting else "")
                if samples is None:
                    continue
                for frame in frames.push(samples):
                    sequence += 1
                    active_model = None if conversation and conversation.suppress_wake else model
                    level_db, score = predict_frame(active_model, frame)
                    emit("frame", level_db=level_db, score=score, sequence=sequence)
                    if conversation:
                        conversation.feed(sequence, frame.astype("<i2", copy=False).tobytes())
        finally:
            with contextlib.ExitStack() as cleanup:
                if reminders:
                    cleanup.callback(reminders.close)
                cleanup.callback(calendar_browser.close)
                cleanup.callback(ntfy_settings.close)
                if research:
                    cleanup.callback(research.close)
                if play_tv:
                    cleanup.callback(play_tv.close)
                if frames:
                    cleanup.callback(frames.close)
                if conversation:
                    cleanup.callback(conversation.close)
                elif api:
                    cleanup.callback(api.close)
    emit("stopped")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, default=Path("models/xupon.onnx"))
    parser.add_argument("--device", type=int)
    parser.add_argument("--list-devices", action="store_true")
    parser.add_argument("--raw-audio", action="store_true")
    parser.add_argument("--denoise", action="store_true")
    parser.add_argument("--no-transcription", action="store_true")
    parser.add_argument("--no-answer", action="store_true")
    parser.add_argument("--no-voice", action="store_true")
    parser.add_argument("--playback-backend", choices=("auto", "windows", "pulse"), default="auto")
    parser.add_argument("--cloud-project")
    parser.add_argument("--pipeline", choices=("streaming", "legacy"), default="streaming")
    args = parser.parse_args()
    if args.list_devices:
        if args.pipeline == "streaming" and args.playback_backend != "pulse":
            from audio_host import AudioHost
            with AudioHost() as host:
                print("Entrada padrão do Windows: " + host.name)
                print("Saída padrão do Windows: " + host.output_name)
            return
        import sounddevice as sd

        default = sd.default.device[0]
        inputs = [(i, device) for i, device in enumerate(sd.query_devices()) if device["max_input_channels"] > 0]
        if not inputs:
            raise RuntimeError("Nenhum microfone disponível. No WSL, verifique o áudio do WSLg/PulseAudio.")
        for index, device in inputs:
            print(f"{'*' if index == default else ' '} {index}: {device['name']}")
        print("* entrada padrão do sistema")
    else:
        listen(args)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except BrokenPipeError:
        pass  # O processo Rust encerrou a sessão.
    except Exception as error:
        traceback.print_exc(file=sys.stderr)
        emit("error", message=f"{type(error).__name__}: {error}. Verifique scripts/setup.sh e logs/worker.log.")
        sys.exit(1)
