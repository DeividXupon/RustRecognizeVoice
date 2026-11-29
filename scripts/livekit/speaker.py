"""Exercise local speaker matching against public enrollment and held-out audio."""

import io
import os
import threading
import wave
from pathlib import Path

import requests

from livekit.catalog import Probe
from livekit.checks import require
from xupon.bootstrap.providers import Providers
from xupon.features.people.registration import save_registration
from xupon.features.people.sqlite_store import installed_people
from xupon.storage.database import Database, activate
from xupon.storage.migration import initialize

FIXTURES = (
    "https://raw.githubusercontent.com/csukuangfj/sr-data/"
    "92b4978ba6b4358e95be385e51e86ece86524d33/"
)


def sample(client: requests.Session, name: str) -> bytes:
    """Read one pinned public WAV as mono 16 kHz PCM16 for the test installation."""
    response = client.get(FIXTURES + name, timeout=(5, 10))
    response.raise_for_status()
    with wave.open(io.BytesIO(response.content), "rb") as wav:
        require(
            (wav.getnchannels(), wav.getsampwidth(), wav.getframerate())
            == (1, 2, 16000)
        )
        require(16000 <= wav.getnframes() <= 16000 * 15)
        return wav.readframes(wav.getnframes())


async def identify_sherpa(case: Probe) -> None:
    """Given local enrollment for two voices from the public Sherpa recordings,
    When the production factory runs the pinned INT8 weights on held-out PCM,
    Then both enrolled recordings resolve to their profiles and a third voice stays unknown.
    Source: docs/engineering/providers.md#sherpa-onnx-cam-int8
    """
    os.environ["XUPON_SPEAKER_IDENTIFICATION_PROVIDER"] = case.key.split(".")[1]
    database = Database(Path.cwd())
    initialize(database)
    activate(database)
    store = installed_people()
    expected = (("Taylor", "fangjun"), ("Casey", "leijun"))
    with requests.Session() as client:
        for name, voice in expected:
            enrollment = [
                sample(client, f"enroll/{voice}-sr-{take}.wav") for take in (1, 2)
            ]
            save_registration(store, name, "", enrollment, "synthetic probe phrase")
        identifier = Providers.from_config().speaker_identifier()
        if identifier is None:
            raise RuntimeError("Missing identifier")
        for name, voice in expected:
            fields = identifier.identify(
                sample(client, f"test/{voice}-test-sr-1.wav"), threading.Event()
            )
            profile = store.by_speaker(fields)
            require(
                fields["phase"] == "known"
                and profile is not None
                and profile["name"] == name
            )
        unknown = identifier.identify(
            sample(client, "test/liudehua-test-sr-1.wav"), threading.Event()
        )
    require(
        unknown["phase"] == "unknown"
        and unknown["speaker_id"] == ""
        and store.by_speaker(unknown) is None
    )
