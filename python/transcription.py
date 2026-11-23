"""Captura após a ativação e coordenação da transcrição de comandos."""

from collections import deque
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import threading
import time
import unicodedata

SAMPLE_RATE = 16_000
SILENCE_MS = 1_000
INITIAL_SPEECH_MS = 5_000
SPEECH_PREROLL_MS = 320
STREAM_IDLE_S = 2.0
BEEP_INTERVAL_S = 3.5
ATTENTION_DELAY_MS = 2500
ATTENTION_INTERVAL_S = 2.5
MAX_COMMAND_MS = 30_000
VAD_FRAME_MS = 32
VAD_FRAME_BYTES = 1024  # Silero: 512 amostras de 16 kHz.
CONFIRM_MS = 96
FINAL_TIMEOUT_S = 10
SMART_SILENCE_MIN_MS = 500
SMART_SILENCE_MAX_MS = 2_500
STREAM_STALL_S = 10.0


def unfinished_thought(text):
    """Pistas conservadoras de hesitação; complementam a prosódia do Smart Turn.

    Pontuação automática do STT não transforma 'uma dúvida em.' em pergunta.
    Respostas curtas válidas, como sim/não/ok, não são hesitações.
    """
    text = "".join(c for c in unicodedata.normalize("NFD", text.casefold())
                   if not unicodedata.combining(c))
    words = re.findall(r"\w+", text)
    if words[:2] in (["xupon", "esculta"], ["xupon", "escuta"]):
        words = words[2:]
    if not words:
        return False
    if all(word in {"eh", "e", "hum", "hmm", "ahn", "ah", "uh", "tipo"} for word in words):
        return True
    if words[-1] in {"em", "com", "de", "do", "da", "dos", "das", "sobre", "para", "pra", "por", "se", "mas",
                     "uma", "um", "o", "a", "os", "as", "eh", "ahn", "hmm", "hum"}:
        return True
    if words[-1] in {"e", "que", "porque"} and not text.rstrip().endswith("?"):
        return True
    phrase = " ".join(word for index, word in enumerate(words) if index == 0 or word != words[index - 1])
    return phrase in {"tenho uma duvida", "estou com uma duvida", "to com uma duvida",
                      "uma duvida", "com uma duvida", "eu queria", "eu quero", "queria saber", "eu queria saber",
                      "deixa eu pensar", "deixe eu pensar", "como e que"}


def gcloud(*arguments):
    executable = shutil.which("gcloud")
    if not executable:
        local = Path.home() / ".local/bin/gcloud"
        if local.is_file():
            executable = str(local)
    if not executable:
        raise RuntimeError("Instale o gcloud e execute gcloud auth login no WSL.")
    try:
        result = subprocess.run(
            [executable, *arguments, "--quiet"], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError("O gcloud não respondeu. Confira sua conexão e o login.") from error
    if result.returncode:
        # Não propaga tokens, URLs de autorização ou conteúdo do stderr para a TUI.
        raise RuntimeError("O login do Google Cloud falhou. Execute gcloud auth login no WSL.")
    return result.stdout.strip()


def resolve_project(explicit=None):
    project = explicit or os.environ.get("GOOGLE_CLOUD_PROJECT")
    config = Path("config/cloud.json")
    if not project and config.is_file():
        project = json.loads(config.read_text()).get("project_id")
    if not project:
        project = gcloud("config", "get-value", "project")
    if not isinstance(project, str) or not re.fullmatch(r"(?:[a-z][a-z0-9-]{4,61}[a-z0-9]|[0-9]+)", project):
        raise RuntimeError("Defina o projeto em config/cloud.json ou use --cloud-project ID.")
    return project


class SileroVad:
    """Silero v6.2.3, CPU/ONNX, sem Torch e sem modificar o áudio enviado."""

    def __init__(self, path="models/silero_vad.onnx"):
        import numpy as np
        import onnxruntime as ort

        if not Path(path).is_file():
            raise RuntimeError("Falta o Silero VAD. Execute .venv/bin/python scripts/download-models.py.")
        options = ort.SessionOptions()
        options.inter_op_num_threads = options.intra_op_num_threads = 1
        self.session = ort.InferenceSession(str(path), sess_options=options,
                                            providers=["CPUExecutionProvider"])
        self.np = np
        self.reset()

    def reset(self):
        self.state = self.np.zeros((2, 1, 128), dtype=self.np.float32)
        self.context = self.np.zeros((1, 64), dtype=self.np.float32)

    def probability(self, pcm):
        np = self.np
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32).reshape(1, 512) / 32768.0
        audio = np.concatenate((self.context, samples), axis=1)
        probability, self.state = self.session.run(None, {
            "input": audio, "state": self.state, "sr": np.array(SAMPLE_RATE, dtype=np.int64),
        })
        self.context = samples[:, -64:].copy()
        return float(probability[0][0])


class CommandCapture:
    """Endpoint em tempo de áudio: início, pausa após fala e limite absoluto."""

    def __init__(self, vad=None, silence_limit_ms=SILENCE_MS):
        self.vad = vad if vad is not None else SileroVad()
        self.vad.reset()
        self.silence_limit_ms = silence_limit_ms
        self.audio = bytearray()
        self.pending = bytearray()
        self.processed_ms = 0
        self.last_voice_ms = 0
        self.first_voice_ms = None
        self.voice_revision = 0
        self.candidate_ms = 0
        self.speaking = self.has_voice = False
        self.done = False
        self.reason = ""

    @property
    def elapsed_ms(self):
        return len(self.audio) * 1000 // (SAMPLE_RATE * 2)

    @property
    def silence_ms(self):
        return max(0, self.processed_ms - self.last_voice_ms) if self.has_voice else 0

    def feed(self, pcm):
        if len(pcm) % 2:
            raise ValueError("O comando precisa conter PCM de 16 bits.")
        if self.done:
            return b""
        accepted = pcm[:SAMPLE_RATE * 2 * MAX_COMMAND_MS // 1000 - len(self.audio)]
        self.audio.extend(accepted)
        self.pending.extend(accepted)
        while len(self.pending) >= VAD_FRAME_BYTES:
            frame = bytes(self.pending[:VAD_FRAME_BYTES])
            del self.pending[:VAD_FRAME_BYTES]
            self.processed_ms += VAD_FRAME_MS
            probability = self.vad.probability(frame)
            if probability >= (0.35 if self.speaking else 0.6):
                # Até um novo fonema ainda não confirmado invalida uma análise
                # de fim da pausa anterior, evitando cortar o início da palavra.
                self.voice_revision = self.processed_ms
                self.candidate_ms += VAD_FRAME_MS
                if self.candidate_ms >= CONFIRM_MS:
                    if not self.has_voice:
                        self.first_voice_ms = self.processed_ms - self.candidate_ms
                    self.speaking = self.has_voice = True
                    self.last_voice_ms = self.processed_ms
            else:
                self.speaking = False
                self.candidate_ms = 0
        if self.elapsed_ms >= MAX_COMMAND_MS:
            self.stop("limit")
        elif (not (0 < self.candidate_ms < CONFIRM_MS)
              and (self.silence_ms >= self.silence_limit_ms
                   or (not self.has_voice and self.elapsed_ms >= INITIAL_SPEECH_MS))):
            self.stop("silence")
        return accepted

    def stop(self, reason):
        self.done = True
        self.reason = reason


def duration_ms(duration):
    return round(duration.total_seconds() * 1000)


class Transcript:
    """Acumula segmentos finais e substitui, em vez de anexar, os parciais."""

    def __init__(self):
        self.final = []
        self.interim = []
        self.final_end_ms = 0
        self.word_end_ms = 0
        self.result_end_ms = 0

    @property
    def text(self):
        return " ".join(self.final + self.interim).strip()

    def update(self, results):
        self.interim = []
        for result in results:
            end_ms = duration_ms(result.result_end_time)
            self.result_end_ms = max(self.result_end_ms, end_ms)
            if not result.alternatives or end_ms <= self.final_end_ms:
                continue
            alternative = result.alternatives[0]
            text = alternative.transcript.strip()
            if alternative.words:
                self.word_end_ms = max(self.word_end_ms, duration_ms(alternative.words[-1].end_time))
            if result.is_final:
                self.final.append(text)
                self.final_end_ms = end_ms
            else:
                self.interim.append(text)


class GoogleSpeech:
    def __init__(self, project=None, smart_turn=False):
        # Verifica as dependências e o login antes de anunciar disponibilidade.
        from google.cloud import speech_v1

        self.speech = speech_v1
        self.smart_turn = smart_turn
        self.project = resolve_project(project)
        self._client = None
        self._client_lock = threading.Lock()
        self._closed = False
        if smart_turn:
            from cloud_auth import SharedGoogleCredentials, get_google_auth
            self.credentials = SharedGoogleCredentials(get_google_auth(), self.project)
        else:
            self._access_token()

    @staticmethod
    def _access_token():
        token = gcloud("auth", "print-access-token")
        if not token or any(character.isspace() for character in token):
            raise RuntimeError("Credencial inválida. Execute gcloud auth login no WSL.")
        return token

    def client(self):
        from google.oauth2.credentials import Credentials

        if self.smart_turn:
            with self._client_lock:
                if self._closed:
                    raise RuntimeError("O cliente de transcrição foi encerrado.")
                if self._client is None:
                    self._client = self.speech.SpeechClient(credentials=self.credentials)
                return self._client

        # O token retornado pelo gcloud pode já estar perto de vencer. Deixa o
        # próprio CLI renová-lo por sessão, na thread de rede, sem parar o microfone.
        credentials = Credentials(token=self._access_token(), quota_project_id=self.project)
        return self.speech.SpeechClient(credentials=credentials)

    def close(self):
        with self._client_lock:
            self._closed = True
            if self._client is not None:
                self._client.transport.close()
                self._client = None

    def config(self):
        timeouts = {"speech_start_timeout": {"seconds": 5}}
        if not self.smart_turn:
            timeouts["speech_end_timeout"] = {
                "seconds": SILENCE_MS // 1000,
                "nanos": (SILENCE_MS % 1000) * 1_000_000,
            }
        return self.speech.StreamingRecognitionConfig(
            config=self.speech.RecognitionConfig(
                encoding=self.speech.RecognitionConfig.AudioEncoding.LINEAR16,
                sample_rate_hertz=SAMPLE_RATE, audio_channel_count=1,
                language_code="pt-BR", model="latest_long",
                enable_automatic_punctuation=True, enable_word_time_offsets=True,
            ),
            interim_results=True, enable_voice_activity_events=True,
            # No fluxo novo somente o coordenador local decide o fim do pedido.
            # single_utterance não aceita latest_long.
            voice_activity_timeout=timeouts,
        )

    def open_stream(self, callback):
        return SpeechStream(self, callback)


def cloud_error(error):
    from google.api_core import exceptions

    if isinstance(error, (exceptions.Unauthenticated, exceptions.Unauthorized)):
        return "Execute gcloud auth login novamente e reinicie o painel."
    if isinstance(error, exceptions.PermissionDenied):
        return "Confira a API Speech-to-Text, o faturamento e as permissões do projeto."
    if isinstance(error, exceptions.ResourceExhausted):
        return "A cota do Google Speech-to-Text foi atingida. Tente novamente mais tarde."
    if isinstance(error, exceptions.InvalidArgument):
        return "O Google recusou a configuração de streaming de áudio."
    # Não envia mensagens de gRPC, headers ou credenciais à interface/logs.
    return "Sem resposta do Google Speech-to-Text. Confira a conexão e tente novamente."


class SpeechStream:
    """gRPC fora do microfone; fila limitada, cancelamento e envio em tempo real."""

    def __init__(self, api, callback):
        self.api = api
        self.callback = callback
        self.audio = queue.Queue(maxsize=50)  # Até 4 s de atraso; nunca descarta áudio.
        self.finishing = threading.Event()
        self.cancelled = threading.Event()
        self.responses = None
        self.thread = threading.Thread(target=self._run, name="google-speech", daemon=True)
        self.thread.start()

    def send(self, pcm):
        if self.finishing.is_set() or self.cancelled.is_set():
            return
        # Limita o tamanho dos requests e permite recuperar o início da fala.
        for offset in range(0, len(pcm), 2560):
            try:
                self.audio.put_nowait(pcm[offset:offset + 2560])
            except queue.Full as error:
                raise RuntimeError("A conexão não acompanhou o áudio. Tente novamente.") from error

    def finish(self):
        self.finishing.set()

    def cancel(self):
        self.cancelled.set()
        self.finishing.set()
        if self.responses is not None:
            self.responses.cancel()

    def _requests(self):
        deadline = time.monotonic()
        while not self.cancelled.is_set():
            try:
                pcm = self.audio.get(timeout=0.05)
            except queue.Empty:
                if self.finishing.is_set():
                    return
                continue
            if self.cancelled.wait(max(0, deadline - time.monotonic())):
                return
            yield self.api.speech.StreamingRecognizeRequest(audio_content=pcm)
            # Não dispara o buffer em rajada: os timeouts do Google contam bytes.
            deadline = max(deadline, time.monotonic()) + len(pcm) / (SAMPLE_RATE * 2)

    def _run(self):
        client = None
        transcript = Transcript()
        try:
            client = self.api.client()
            if self.cancelled.is_set():
                return
            self.responses = client.streaming_recognize(
                config=self.api.config(), requests=self._requests(), retry=None, timeout=45,
            )
            if self.cancelled.is_set():
                self.responses.cancel()
                return
            self.callback({"kind": "streaming"})
            for response in self.responses:
                if self.cancelled.is_set():
                    return
                if response.error.code:
                    from google.api_core.exceptions import from_grpc_status
                    raise from_grpc_status(response.error.code, "Speech streaming failed")
                if response.results:
                    transcript.update(response.results)
                    self.callback({"kind": "partial", "text": transcript.text,
                                   "word_end_ms": transcript.word_end_ms,
                                   "result_end_ms": transcript.result_end_ms})
                if response.speech_event_type in (1, 4):
                    if getattr(self.api, "smart_turn", False) is not True:
                        self.finish()
                    self.callback({"kind": "endpoint"})
            if not self.cancelled.is_set():
                # Exibe somente texto finalizado como resultado concluído.
                self.callback({"kind": "done", "text": " ".join(transcript.final).strip()})
        except Exception as error:
            if not self.cancelled.is_set():
                self.callback({"kind": "error", "message": cloud_error(error)})
        finally:
            if client is not None and getattr(self.api, "smart_turn", False) is not True:
                client.transport.close()


class CommandTranscriber:
    """Uma ativação por vez. Só o loop do microfone publica eventos da interface."""

    def __init__(self, api, emit, capture_factory=None, clock=time.monotonic,
                 smart_turn=False, turn_detector=None, audio_ready=None,
                 listening_feedback=False, hesitation_ms=8000):
        self.api, self.emit, self.clock = api, emit, clock
        self.audio_ready = audio_ready
        self.audio_sent = False
        self.smart_turn = smart_turn
        self.listening_feedback = listening_feedback
        self.hesitation_ms = hesitation_ms
        self.turn_incomplete = False
        self.turn_detector = None
        self.turn_detector_issue = ""
        self.endpoint_metrics = []
        if smart_turn:
            from smart_turn import SmartTurn, TurnDetectorWorker
            try:
                self.turn_detector = TurnDetectorWorker(turn_detector if turn_detector is not None else SmartTurn())
            except Exception as error:
                self.turn_detector_issue = (str(error) if isinstance(error, RuntimeError) else
                                            "Smart Turn indisponível; usando pausa de 1 s.")
            # Impede que uma configuração anterior feche a RPC no meio da pausa.
            if hasattr(self.api, "smart_turn"):
                self.api.smart_turn = True
        if capture_factory is None:
            vad = SileroVad()
            capture_factory = lambda: CommandCapture(vad)
        self.capture_factory = capture_factory
        self.history = deque(maxlen=50)
        self.capture = self.stream = self.request_id = None
        self.results = queue.Queue()
        self.last_sequence = 0
        self.text = ""
        self.deadline = None
        self.words = ()
        self.progress_deadline = None
        self.last_beep = None  # Compartilhado pelos dois avisos e entre ativações.
        self.progress_started = None
        self.progress_warned = False
        self.progress_window_s = STREAM_IDLE_S
        self.turn_epoch = 0
        self.pending_turn_token = None
        self.last_turn_check_ms = None
        self.last_voice_revision = None

    @property
    def busy(self):
        return self.request_id is not None

    def start(self, request_id, after_frame):
        if self.busy:
            return False
        if after_frame > self.last_sequence or (self.history and after_frame < self.history[0][0] - 1):
            self.emit("transcription", id=request_id, phase="error",
                      message="A ativação chegou com atraso. Diga a palavra novamente.")
            return False
        self.capture = self.capture_factory()
        if self.smart_turn:
            self.capture.silence_limit_ms = SMART_SILENCE_MAX_MS if self.turn_detector else SILENCE_MS
        self.turn_epoch += 1
        if self.turn_detector:
            self.turn_detector.reset()
        self.pending_turn_token = self.last_turn_check_ms = self.last_voice_revision = None
        self.endpoint_metrics = []
        self.request_id, self.text, self.deadline = request_id, "", None
        self.turn_incomplete = False
        self.audio_sent = False
        self.words, self.progress_deadline = (), None
        self.progress_started, self.progress_warned = None, False
        self._progress()
        for sequence, pcm in self.history:
            if sequence > after_frame and self.capture is not None and not self.capture.done:
                self._feed_capture(pcm)
        return True

    def feed(self, sequence, pcm):
        self.last_sequence = sequence
        self.history.append((sequence, pcm))
        if self.capture is not None and not self.capture.done:
            self._feed_capture(pcm)

    def _progress(self):
        message = self.turn_detector_issue
        if self.progress_warned:
            message = "A transcrição está demorando; continuo ouvindo sua fala."
        if self.listening_feedback and self._thinking() and self.capture.silence_ms >= ATTENTION_DELAY_MS:
            remaining = max(0, (self.hesitation_ms - self.capture.silence_ms + 999) // 1000)
            message = f"Pode concluir seu raciocínio · aguardando {remaining}s"
        self.emit("transcription", id=self.request_id, phase="capturing", text=self.text,
                  elapsed_ms=self.capture.elapsed_ms, silence_ms=self.capture.silence_ms,
                  message=message)

    def _maybe_beep(self):
        if self.capture is None or self.capture.done:
            return
        now = self.clock()
        if self.listening_feedback:
            # O aviso é uma escuta ativa, não uma resposta nem um commit do STT.
            if (self._thinking() and self.capture.silence_ms >= ATTENTION_DELAY_MS
                    and not self.capture.candidate_ms
                    and (self.last_beep is None or now >= self.last_beep + ATTENTION_INTERVAL_S)):
                self.last_beep = now
                self.emit("listening_feedback", id=self.request_id,
                          reason="Pausa para concluir o raciocínio · continuo ouvindo",
                          revision=self.capture.voice_revision)
            return
        silence_half = SILENCE_MS / 2 <= self.capture.silence_ms < SILENCE_MS
        text_half = (self.progress_deadline is not None
                     and self.progress_deadline - self.progress_window_s / 2 <= now < self.progress_deadline)
        if ((silence_half or text_half)
                and (self.last_beep is None or now >= self.last_beep + BEEP_INTERVAL_S)):
            self.last_beep = now
            silence_ms = self.capture.silence_ms
            text_ms = round((self.progress_window_s - (self.progress_deadline - now)) * 1000) if text_half else 0
            if silence_half and text_half:
                reason = f"Sem fala/texto: {silence_ms}/{text_ms}ms"
            elif silence_half:
                reason = f"Pausa sem fala · {silence_ms}ms"
            else:
                reason = f"Sem texto novo · {text_ms}ms"
            self.emit("waiting_beep", id=self.request_id, reason=reason)

    def _thinking(self):
        return unfinished_thought(self.text) or self.turn_incomplete

    def _silence_limit(self):
        if not self.listening_feedback:
            return
        if self._thinking():
            self.capture.silence_limit_ms = self.hesitation_ms
        elif not self.words:
            # O primeiro parcial do Scribe pode chegar depois da primeira pausa.
            self.capture.silence_limit_ms = INITIAL_SPEECH_MS
        else:
            self.capture.silence_limit_ms = SMART_SILENCE_MAX_MS if self.turn_detector else SILENCE_MS

    def _feed_capture(self, pcm):
        self._silence_limit()
        accepted = self.capture.feed(pcm)
        if self.listening_feedback and self.capture.reason == "silence" and self._thinking():
            self.capture.reason = "hesitation"
        self._check_turn()
        try:
            if self.stream is None and self.capture.has_voice:
                request_id = self.request_id
                self.stream = self.api.open_stream(lambda result: self.results.put((request_id, result)))
                # Envia os primeiros fonemas com uma margem curta, sem enfileirar
                # os segundos de espera inicial (a fila de rede comporta só 4 s).
                start_ms = max(0, self.capture.first_voice_ms - SPEECH_PREROLL_MS)
                start_byte = start_ms * SAMPLE_RATE * 2 // 1000
                self.stream.send(bytes(self.capture.audio[start_byte:]))
            elif self.stream is not None:
                self.stream.send(accepted)
        except Exception as error:
            self._complete("error", message=str(error))
            return
        if self.capture.done:
            self._finish_capture()
        else:
            self._progress()
            self._maybe_beep()

    def _finish_capture(self):
        self.progress_deadline = None
        self._publish_audio()
        if self.stream is None:
            self._complete("done", message="Nenhuma fala detectada após a ativação.")
            return
        self.stream.finish()
        self.deadline = self.clock() + FINAL_TIMEOUT_S
        reasons = {
            "limit": "Limite de 30 s atingido. Finalizando…",
            "words": f"{self.progress_window_s:g} s sem texto novo. Finalizando transcrição…",
            "semantic": "Fim da fala confirmado. Finalizando transcrição…",
            "hesitation": "Pausa prolongada. Vou ajudar você a continuar…",
        }
        self.emit("transcription", id=self.request_id, phase="transcribing", text=self.text,
                  elapsed_ms=self.capture.elapsed_ms, silence_ms=self.capture.silence_ms,
                  message=reasons.get(self.capture.reason, "Finalizando transcrição…"))

    def _complete(self, phase, text="", message=""):
        if phase == "done":
            self._publish_audio()
        self.emit("transcription", id=self.request_id, phase=phase, text=text, message=message,
                  endpoint_reason=self.capture.reason if self.capture else "",
                  endpoint_metrics=self.endpoint_metrics)
        self.close()

    def _publish_audio(self):
        """Entrega uma cópia da fala finalizada, uma vez, sem espera de rede."""
        capture = self.capture
        if self.audio_ready is None or self.audio_sent or capture is None or not capture.has_voice:
            return
        self.audio_sent = True
        start_ms = max(0, capture.first_voice_ms - SPEECH_PREROLL_MS)
        end_ms = min(capture.elapsed_ms, capture.last_voice_ms + 160)
        pcm = bytes(capture.audio[start_ms * SAMPLE_RATE * 2 // 1000:
                                  end_ms * SAMPLE_RATE * 2 // 1000])
        try:
            self.audio_ready(self.request_id, pcm)
        except Exception:
            # Identificação é só informativa: nunca derruba a captura ou o STT.
            self.emit("speaker", id=self.request_id, phase="error", speaker_id="",
                      message="Não foi possível iniciar a identificação da voz.")

    def close(self):
        if self.stream is not None:
            self.stream.cancel()
        self.capture = self.stream = self.request_id = self.deadline = None
        self.progress_deadline = None
        self.progress_started = None
        self.pending_turn_token = None
        if self.turn_detector:
            self.turn_detector.reset()

    def shutdown(self):
        """Encerramento final; close() continua disponível para trocar de turno."""
        self.close()
        if self.turn_detector:
            self.turn_detector.close()

    def _check_turn(self):
        capture = self.capture
        if self.turn_detector is None or capture is None or capture.done:
            return
        revision = capture.voice_revision
        if revision != self.last_voice_revision:
            self.turn_detector.reset()
            self.last_voice_revision = revision
            self.pending_turn_token = self.last_turn_check_ms = None
            self.turn_incomplete = False
        result = self.turn_detector.poll()
        if result is not None and result["token"] == self.pending_turn_token:
            self.pending_turn_token = None
            self.endpoint_metrics.append({"elapsed_ms": capture.elapsed_ms,
                                          "silence_ms": capture.silence_ms,
                                          "probability": result["probability"],
                                          "duration_ms": result["duration_ms"],
                                          "error": result["error"]})
            if result["error"]:
                self.turn_detector_issue = result["error"]
                self.turn_detector.close(wait=False)
                self.turn_detector = None
                capture.silence_limit_ms = SILENCE_MS
                self._silence_limit()
                if capture.silence_ms >= capture.silence_limit_ms and not capture.candidate_ms:
                    capture.stop("silence")
            elif self.listening_feedback and (unfinished_thought(self.text) or not self.words
                                               or result["probability"] <= 0.5):
                self.turn_incomplete = result["probability"] <= 0.5
                self._silence_limit()
            elif (result["probability"] > 0.5 and capture.has_voice
                  and capture.silence_ms >= SMART_SILENCE_MIN_MS and not capture.candidate_ms):
                capture.stop("semantic")
        if (self.turn_detector is not None and not capture.done and capture.has_voice
                and not capture.candidate_ms and capture.silence_ms >= SMART_SILENCE_MIN_MS
                and self.pending_turn_token is None
                and (self.last_turn_check_ms is None
                     or capture.processed_ms - self.last_turn_check_ms >= SMART_SILENCE_MIN_MS)):
            self.last_turn_check_ms = capture.processed_ms
            self.pending_turn_token = (self.turn_epoch, revision, capture.processed_ms)
            self.turn_detector.submit(self.pending_turn_token, capture.audio)

    def _text_progress(self, initial=False):
        self.progress_started = self.clock()
        self.progress_window_s = STREAM_IDLE_S
        if initial and not self.smart_turn:
            # O Scribe processa o primeiro trecho após acumular cerca de 2 s.
            # No legacy, aguarda esse primeiro resultado antes de exigir
            # novidades a cada 2 s. O endpoint local de silêncio não muda.
            self.progress_window_s = max(STREAM_IDLE_S, getattr(self.api, "initial_text_timeout_s", STREAM_IDLE_S))
        self.progress_deadline = self.progress_started + self.progress_window_s
        self.progress_warned = False

    def input_lost(self):
        # Não une fonemas de antes e depois da reconexão nem envia comando incompleto.
        self.history.clear()
        if self.busy:
            self._complete("error", message="O microfone desconectou durante o comando. Diga a palavra novamente após reconectar.")

    def poll(self):
        while True:
            try:
                request_id, result = self.results.get_nowait()
            except queue.Empty:
                break
            if request_id != self.request_id or not self.busy:
                continue
            kind = result["kind"]
            if kind == "streaming":
                if not self.capture.done and self.progress_deadline is None:
                    # A conexão já abriu. Login e conexão inicial não gastam a janela.
                    self._text_progress(initial=True)
            elif kind == "partial":
                self.text = result["text"]
                if not self.capture.done:
                    words = tuple(re.findall(r"\w+", self.text.casefold()))
                    # Duplicatas, texto vazio, pontuação e timestamps não são novidade.
                    if words and words != self.words:
                        self.words = words
                        self._text_progress()
                    self._silence_limit()
                    self._progress()
            elif kind == "endpoint":
                if not self.capture.done and not self.smart_turn:
                    self.capture.stop("cloud")
                    self._finish_capture()
            elif kind == "done":
                if self.smart_turn and not self.capture.done:
                    self._complete("error", message="A transcrição encerrou antes do fim da fala. Tente novamente.")
                    continue
                text = result["text"]
                self._complete("done", text=text,
                               message="" if text else "Nenhum texto reconhecido nesta ativação.")
            elif kind == "error":
                self._complete("error", message=result["message"])
        if self.capture is not None and not self.capture.done:
            self._check_turn()
            if self.capture.done:
                self._finish_capture()
        if (self.capture is not None and not self.capture.done
                and self.progress_deadline is not None and self.clock() >= self.progress_deadline):
            if self.smart_turn:
                if (self.clock() >= self.progress_started + STREAM_STALL_S
                        and not (self.listening_feedback and self._thinking()
                                 and self.capture.silence_ms >= 1000)):
                    self._complete("error", message="A transcrição ficou 10 s sem avançar. Tente novamente.")
                elif not self.progress_warned:
                    self.progress_warned = True
                    self._progress()
            else:
                # Compatibilidade com o fluxo anterior selecionável.
                self.capture.stop("words")
                self._finish_capture()
        if self.deadline is not None and self.clock() >= self.deadline:
            self._complete("error", message="A transcrição demorou para finalizar. Tente novamente.")
        self._maybe_beep()
