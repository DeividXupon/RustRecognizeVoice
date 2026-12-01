"""Adapt final-only PCM capture to local Parakeet inference."""

from xupon.voice_interaction.speech_input.buffered import BufferedSpeech


class UncloseSpeech(BufferedSpeech):
    """Run the loaded Parakeet model after the local endpoint."""

    provider = "uncloseai"
    model = "parakeet-tdt-0.6b-v3"
    unavailable_message = "stt.uncloseai_unavailable"
