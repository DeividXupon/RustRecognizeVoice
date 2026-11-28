"""Validate PCM encoding and WAV bounds before passing synthesized audio to the player."""
import io
import wave

from xupon.bootstrap.regional import message as localized
from xupon.voice_interaction.speech_output.ports import VoiceError

MAX_AUDIO_BYTES = 12_000_000

def validate_wav(audio: bytes) -> bytes:
    """Require complete, bounded 24 kHz mono PCM16 WAV data. Raise VoiceError for incomplete or incompatible audio."""
    try:
        if not audio or len(audio) > MAX_AUDIO_BYTES:
            raise ValueError()
        with wave.open(io.BytesIO(audio), "rb") as reader:
            frames = reader.getnframes()
            if (audio[:4] != b"RIFF" or int.from_bytes(audio[4:8], "little") + 8 != len(audio)
                    or reader.getcomptype() != "NONE" or reader.getnchannels() != 1
                    or reader.getsampwidth() != 2 or reader.getframerate() != 24000
                    or not 1 <= frames <= 24000 * 240
                    or len(reader.readframes(frames)) != frames * 2):
                raise ValueError()
    except (ValueError, wave.Error, EOFError) as error:
        raise VoiceError(localized("audio.the_speech_service_returned_invalid_audio")) from error
    return audio
