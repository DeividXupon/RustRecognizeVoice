"""Buffer one mono PCM16 command and find its endpoint before committing it to STT."""

from xupon.bootstrap.regional import message as localized
from xupon.voice_interaction.capture.ports import VoiceActivityDetector
from xupon.voice_interaction.capture.silero import SileroVad

SAMPLE_RATE = 16_000
SILENCE_MS = 1_000
INITIAL_SPEECH_MS = 5_000
MAX_COMMAND_MS = 30_000
VAD_FRAME_MS = 32
VAD_FRAME_BYTES = 1024  # Silero expects 512 PCM16 samples at 16 kHz.
CONFIRM_MS = 96


class CommandCapture:
    """Bound the recording and track confirmed voice, silence and the local stop reason."""

    def __init__(self, vad: VoiceActivityDetector | None = None, silence_limit_ms: int = SILENCE_MS) -> None:
        """Reset the detector and set the silence timeout in milliseconds."""
        self.vad = vad if vad is not None else SileroVad()
        self.vad.reset()
        self.silence_limit_ms = silence_limit_ms
        self.audio = bytearray()
        self.pending = bytearray()
        self.processed_ms = 0
        self.last_voice_ms = 0
        self.first_voice_ms: int | None = None
        self.voice_revision = 0
        self.candidate_ms = 0
        self.speaking = self.has_voice = False
        self.done = False
        self.reason = ""

    @property
    def elapsed_ms(self) -> int:
        """Return captured duration using mono 16 kHz PCM16 byte count."""
        return len(self.audio) * 1000 // (SAMPLE_RATE * 2)

    @property
    def silence_ms(self) -> int:
        """Return processed time since confirmed speech or zero before speech starts."""
        return max(0, self.processed_ms - self.last_voice_ms) if self.has_voice else 0

    def feed(self, pcm: bytes) -> bytes:
        """Accept samples within the command limit and update onset, silence and stop state."""
        if len(pcm) % 2:
            raise ValueError(localized("transcription.commands_must_contain_16_bit_pcm"))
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
            # A higher onset threshold and 96 ms of evidence reject brief noise spikes.
            # The lower continuation threshold keeps quiet parts of the same word together.
            if probability >= (0.35 if self.speaking else 0.6):
                # Even an unconfirmed new phoneme invalidates the previous pause prediction.
                # Otherwise the endpoint could cut off the next word.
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

    def stop(self, reason: str) -> None:
        """Record the terminal reason so further input cannot extend the command."""
        self.done = True
        self.reason = reason
