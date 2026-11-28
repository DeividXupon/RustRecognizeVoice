#!/usr/bin/env python3
"""Start the embedded worker with deterministic external services and timestamp its public events."""

from __future__ import annotations

import os
import socket
import sys
from functools import partial
from pathlib import Path

from benchkit.devices import PacedOutput, ReplayCue, ReplayInput, observed_output
from benchkit.providers import (
    Identity,
    ObservedCalendar,
    Recognizer,
    RetryProbe,
    Router,
    Voice,
    writer_binding,
)
from benchkit.signals import mark
from xupon.adapters.audio.portaudio import microphone
from xupon.adapters.speaker_identification.elevenlabs import identifier
from xupon.bootstrap import providers, routed_replies, worker
from xupon.bootstrap.cli import run_worker
from xupon.bootstrap.protocol import emit
from xupon.voice_interaction.speech_output import chime, legacy, playback


def offline(event: str, args: tuple[object, ...]) -> None:
    """Disallow Internet service connections while preserving local Unix audio devices."""
    if (
        event == "socket.connect"
        and isinstance(args[0], socket.socket)
        and args[0].family in (socket.AF_INET, socket.AF_INET6)
    ):
        mark("network_attempt")
        raise PermissionError("Offline benchmark attempted a network connection")


def main() -> None:
    """Bind only external boundaries and call the same entry point that the release launcher requested."""
    if sys.argv[1:4] != ["-u", "-m", "xupon.bootstrap.worker"] or not Path(
        worker.__file__
    ).is_relative_to(os.environ["XUPON_RESOURCES"]):
        raise ValueError("Expected the embedded Xupon worker")
    del sys.argv[1:4]
    sys.addaudithook(offline)
    batch: RetryProbe | None = None

    def replies(options: providers.ReplyOptions) -> RetryProbe:
        """Retain the packaged coordinator and replace its model and writer transports."""
        nonlocal batch
        batch = RetryProbe(routed_replies.routed_replies(options, writer_binding))
        return batch

    def observed(event: str, **fields: object) -> None:
        """Forward events unchanged and record only workload-relevant numeric milestones."""
        emit(event, **fields)
        phase = fields.get("phase")
        number = fields.get("id", 0)
        turn = number if isinstance(number, int) else 0
        if event == "frame" and isinstance(seq := fields.get("sequence"), int):
            mark("frame", seq)
        elif event == "ready":
            mark("ready" if fields.get("model_loaded") is True else "model_failed")
        elif event == "speech_ready":
            mark("services_failed" if fields.get("issue") else "services_ready")
        elif event == "turn_started":
            mark("wake", turn)
        elif event == "transcription" and phase == "done":
            mark("stt", turn)
        elif event == "microphone_state" and fields.get("recovering") is True:
            mark("disconnected")
        elif (
            event == "error"
            or phase == "error"
            and event in ("transcription", "answer", "voice")
        ):
            mark("worker_error")
        elif event == "voice" and phase in ("done", "cancelled"):
            mark("voice_" + str(phase), turn)
            if (
                phase == "done"
                and os.environ["XUPON_BENCH_CASE"] == "voice.turn"
                and batch
                and batch.retry
            ):
                batch.retry()
                mark("retry_done", turn)

    # Each benchmark owns one disposable worker process. Bind at its composition root.
    setattr(worker, "emit", observed)
    setattr(worker, "calendar_service", ObservedCalendar)
    setattr(providers, "eleven_recognizer", lambda project, streaming: Recognizer())
    setattr(providers, "batch_eleven", Voice)
    setattr(providers, "batch_gemini", replies)
    setattr(routed_replies, "build_router", lambda project, settings: Router())
    setattr(identifier, "SpeakerIdentifier", Identity)
    setattr(
        legacy,
        "VoiceWorker",
        partial(legacy.VoiceWorker, player_factory=observed_output),
    )
    if os.environ["XUPON_BENCH_AUDIO"] == "replay":
        setattr(playback, "Playback", PacedOutput)
        setattr(chime, "LocalChime", ReplayCue)
        setattr(chime, "WindowsChime", ReplayCue)
        setattr(
            microphone,
            "Microphone",
            partial(microphone.Microphone, factory=ReplayInput),
        )
    run_worker(worker.main)


if __name__ == "__main__":
    main()
