"""Parse worker arguments and report devices for the selected audio backend."""

from __future__ import annotations

import argparse
import sys
import traceback
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal

from xupon.adapters.audio.windows_host.paths import host_available
from xupon.bootstrap.regional import message
from xupon.voice_interaction.wake_word.models import DEFAULT_XUPON_THRESHOLD


class WorkerOptions(argparse.Namespace):
    """Typed destination for the command-line parser shared by both worker modes."""

    model: Path
    threshold: float
    managed_wake_model: bool = False
    wake_threshold_override: bool = False
    wake_extractors: Path | None = None
    word: str | None = None
    confirm_frames: int
    cooldown_ms: int
    device: int | None
    list_devices: bool
    raw_audio: bool
    denoise: bool
    no_transcription: bool
    no_answer: bool
    no_voice: bool
    text_only: bool = False
    playback_backend: str
    cloud_project: str | None
    pipeline: str


def parse_args(argv: Sequence[str] | None = None) -> WorkerOptions:
    """Parse worker flags with typed defaults for audio, activation and provider settings."""
    parser = argparse.ArgumentParser(description="Local voice worker")
    parser.add_argument("--model", type=Path)
    parser.add_argument("--word")
    parser.add_argument("--threshold", type=float)
    parser.add_argument("--confirm-frames", type=int, default=1)
    parser.add_argument("--cooldown-ms", type=int, default=2000)
    parser.add_argument("--device", type=int)
    parser.add_argument("--list-devices", action="store_true")
    parser.add_argument("--raw-audio", action="store_true")
    parser.add_argument("--denoise", action="store_true")
    parser.add_argument("--no-transcription", action="store_true")
    parser.add_argument("--no-answer", action="store_true")
    parser.add_argument("--no-voice", action="store_true")
    parser.add_argument("--text-only", action="store_true")
    parser.add_argument(
        "--playback-backend", choices=("auto", "windows", "pulse"), default="auto"
    )
    parser.add_argument("--cloud-project")
    parser.add_argument(
        "--pipeline", choices=("auto", "streaming", "legacy"), default="auto"
    )
    args = parser.parse_args(argv, namespace=WorkerOptions())
    args.managed_wake_model = args.model is None
    if args.model is None:
        args.model = Path("models/xupon.onnx")
    args.wake_threshold_override = args.threshold is not None
    if args.threshold is None:
        args.threshold = DEFAULT_XUPON_THRESHOLD
    if args.text_only:
        if args.no_answer or args.no_transcription or args.list_devices:
            parser.error(
                "--text-only requires replies and cannot be used for device listing"
            )
        args.no_voice = True
    return args


def audio_pipeline(args: WorkerOptions) -> Literal["streaming", "legacy"]:
    """Use the installed WASAPI host automatically on Windows or WSL and PortAudio elsewhere."""
    if (
        args.text_only
        or args.pipeline == "legacy"
        or args.playback_backend == "pulse"
        or args.device is not None
    ):
        return "legacy"
    if args.pipeline == "streaming" or host_available(Path.cwd()):
        return "streaming"
    return "legacy"


def list_devices(args: WorkerOptions) -> None:
    """Report the active WASAPI endpoints or mark the PortAudio system defaults."""
    if audio_pipeline(args) == "streaming":
        from xupon.adapters.audio.windows_host.client import AudioHost

        with AudioHost() as host:
            print(message("windows_input") + ": " + host.name)
            print(message("windows_output") + ": " + host.output_name)
        return
    from xupon.adapters.audio.portaudio.devices import system_devices

    inputs, default, output = system_devices()
    if not inputs:
        raise RuntimeError(message("no_microphones"))
    for index, name in inputs:
        print(f"{'*' if index == default else ' '} {index}: {name}")
    print(
        "* " + message("default_input")
        if default is not None
        else message("microphone.no_default_input")
    )
    if output is not None:
        print(f"{message('default_output')}: {output}")


def dispatch(listen: Callable[[WorkerOptions], None]) -> None:
    """Dispatch to device listing or listening after parsing the selected pipeline's flags."""
    args = parse_args()
    if args.list_devices:
        list_devices(args)
    else:
        listen(args)


def run_worker(start: Callable[[], None]) -> None:
    """Report fatal worker failures over stdout and preserve a nonzero process exit status."""
    from xupon.bootstrap.protocol import emit

    try:
        start()
    except (KeyboardInterrupt, BrokenPipeError):
        pass
    except Exception as error:
        traceback.print_exc(file=sys.stderr)
        emit(
            "error",
            message=message(
                "worker.check_scripts_setup_sh_and_logs",
                __name__=type(error).__name__,
                error=error,
            ),
        )
        sys.exit(1)
