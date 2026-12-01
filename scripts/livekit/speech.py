"""Exercise production voice providers with public synthetic audio in volatile memory."""

import hashlib
import io
import json
import os
import queue
import re
import threading
import time
import wave
from collections.abc import AsyncGenerator
from contextlib import aclosing
from pathlib import Path

import numpy as np

from benchkit.catalog import FIXTURES
from livekit.catalog import ROOT, Probe
from livekit.checks import require
from xupon.bootstrap.providers import Providers
from xupon.voice_interaction.speech_input.ports import RecognitionEvent


def fixture() -> bytes:
    """Bound the billable upload to five seconds of mono 16 kHz signed PCM."""
    pcm = (ROOT / "benchmarks/fixtures/command.s16le").read_bytes()
    require(0 < len(pcm) <= 160000 and len(pcm) % 2 == 0)
    require(hashlib.sha256(pcm).hexdigest() == FIXTURES["command.s16le"])
    return pcm


async def recognize(case: Probe) -> None:
    """Given the public synthetic appointment request in English,
    When the configured production recognizer receives PCM at capture speed,
    Then its final transcript preserves the scheduling request and appointment.
    Source: docs/engineering/voice-interaction.md#from-wake-to-a-final-transcript
    """
    pcm = fixture()
    os.environ["XUPON_STT_PROVIDER"] = case.key.split(".")[1]
    recognizer = Providers.from_config().recognizer(
        project=os.getenv("GOOGLE_CLOUD_PROJECT"), streaming=True
    )
    events: queue.Queue[RecognitionEvent] = queue.Queue()
    try:
        stream = recognizer.open_stream(events.put)
        try:
            for start in range(0, len(pcm), 2560):
                stream.send(pcm[start : start + 2560])
                time.sleep(0.08)
            stream.finish()
            while True:
                event = events.get(timeout=20)
                if event["kind"] == "error":
                    raise RuntimeError(event.get("message", ""))
                if event["kind"] == "done":
                    transcript = event.get("text", "").lower()
                    require("schedul" in transcript and "appointment" in transcript)
                    return
        except queue.Empty as error:
            raise TimeoutError() from error
        finally:
            stream.cancel()
    finally:
        recognizer.close()


async def recognize_parakeet(case: Probe) -> None:
    """Given the public synthetic appointment request and unchanged Parakeet weights,
    When the Xupon worker transcribes the recording with the local model,
    Then the final text preserves the scheduling request and appointment.
    Source: docs/engineering/providers.md#uncloseai-parakeet-v3
    """
    from xupon.adapters.stt.uncloseai.model import MODEL_DIR

    cache = ROOT / MODEL_DIR
    cache.mkdir(parents=True, exist_ok=True)
    MODEL_DIR.parent.mkdir()
    MODEL_DIR.symlink_to(cache, target_is_directory=True)
    await recognize(case)


async def synthesize(case: Probe) -> None:
    """Given a short English sentence and an explicitly configured voice,
    When batch synthesis completes,
    Then the WAV contains non-silent mono PCM16 frames at 24 kHz.
    Source: docs/engineering/providers.md#replace-elevenlabs-speech-output
    """
    voice = Providers.from_config().synthesizer(streaming=False)
    audio = voice.synthesize("The morning sky is clear.", threading.Event())
    check_wav(audio)


def check_wav(audio: bytes) -> None:
    """Check the legacy audio format and require a non-silent waveform."""
    with wave.open(io.BytesIO(audio)) as wav:
        require(
            (wav.getnchannels(), wav.getsampwidth(), wav.getframerate())
            == (1, 2, 24000)
        )
        check_pcm(wav.readframes(wav.getnframes()))


def check_pcm(pcm: bytes) -> None:
    """Require whole PCM16 samples with more than one amplitude."""
    require(bool(pcm) and len(pcm) % 2 == 0)
    samples = np.frombuffer(pcm, dtype="<i2")
    require(bool(np.ptp(samples.astype(np.int32)) > 0))


async def synthesize_piper(case: Probe) -> None:
    """Given a locally running Piper server with a Brazilian Portuguese voice,
    When both production modes synthesize a short public Portuguese reply,
    Then batch returns a non-silent 24 kHz WAV and streaming yields ordered PCM.
    Source: docs/engineering/providers.md#local-piper-synthesis
    """
    os.environ["XUPON_TTS_PROVIDER"] = "piper"
    providers = Providers.from_config()
    text = "Olá, a reunião começa às nove. Até logo!"
    batch = providers.synthesizer(streaming=False)
    check_wav(batch.synthesize(text, threading.Event()))

    async def fragments() -> AsyncGenerator[str, None]:
        """Yield the same test reply over multiple text deltas."""
        yield text[:20]
        yield text[20:]

    stream = providers.synthesizer(streaming=True)
    try:
        async with aclosing(stream.stream(fragments())) as audio:
            segments = [chunk async for chunk in audio]
        require(len(segments) == 2)
        for segment in segments:
            check_pcm(segment)
    finally:
        await stream.aclose()


async def synthesize_openai(case: Probe) -> None:
    """Given a short sentence marked for whispered delivery and an OpenAI project key,
    When the production voice renders it in streaming and legacy modes,
    Then both outputs contain non-silent 24 kHz mono PCM.
    Source: docs/guides/providers.md#openai
    """
    os.environ["XUPON_TTS_PROVIDER"] = "openai"
    providers = Providers.from_config()
    text = "[whispers] The morning sky is clear."
    check_wav(
        providers.synthesizer(streaming=False).synthesize(text, threading.Event())
    )

    async def fragments() -> AsyncGenerator[str, None]:
        """Split the direction across the streaming text boundary."""
        yield text[:4]
        yield text[4:]

    stream = providers.synthesizer(streaming=True)
    try:
        async with aclosing(stream.stream(fragments())) as audio:
            check_pcm(b"".join([chunk async for chunk in audio]))
    finally:
        await stream.aclose()


async def identify(case: Probe) -> None:
    """Given a test enrollment for a different voice and public synthetic speech,
    When the production speaker library identifies the clip,
    Then the speaker is unknown and cannot acquire the enrolled identity.
    Source: docs/engineering/providers.md#replace-the-speaker-identifier
    """
    speaker = os.environ["XUPON_LIVE_SPEAKER_ID"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", speaker) or re.fullmatch(
        "speaker_[0-9]+", speaker
    ):
        raise FileNotFoundError("Test enrollment")
    Path("config/speakers.json").write_text(
        json.dumps({"enabled": True, "speaker_ids": [speaker]})
    )
    identifier = Providers.from_config().speaker_identifier()
    if identifier is None:
        raise RuntimeError("Missing identifier")
    result = identifier.identify(fixture(), threading.Event())
    if result["phase"] == "error":
        raise RuntimeError(result["message"])
    require(result["phase"] == "unknown")
