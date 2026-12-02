"""Parse worker arguments and report devices for the selected audio backend."""

from __future__ import annotations

import argparse
import sys
import traceback
from collections.abc import Callable
from pathlib import Path

from xupon.bootstrap.regional import message


class WorkerOptions(argparse.Namespace):
    """Typed destination for the command-line parser shared by both worker modes."""

    model: Path
    threshold: float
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


def parse_args() -> WorkerOptions:
    """Parse worker flags with typed defaults for audio, activation and provider settings."""
    parser = argparse.ArgumentParser(description="Local voice worker")
    parser.add_argument("--model", type=Path, default=Path("models/xupon.onnx"))
    # Xupon's recording evaluation pairs 0.999622 with one frame and a two-second cooldown.
    # Recheck false activations on continuous negative audio before lowering this default.
    parser.add_argument("--threshold", type=float, default=0.999622)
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
        "--pipeline", choices=("streaming", "legacy"), default="streaming"
    )
    args = parser.parse_args(namespace=WorkerOptions())
    if args.text_only:
        if args.no_answer or args.no_transcription or args.list_devices:
            parser.error(
                "--text-only requires replies and cannot be used for device listing"
            )
        args.no_voice = True
    return args


def list_devices(args: WorkerOptions) -> None:
    """List Windows host endpoints or native input devices according to the selected pipeline."""
    if (
        args.pipeline == "streaming"
        and args.playback_backend != "pulse"
        and args.device is None
    ):
        from xupon.adapters.audio.windows_host.client import AudioHost

        with AudioHost() as host:
            print(message("windows_input") + ": " + host.name)
            print(message("windows_output") + ": " + host.output_name)
        return
    import sounddevice as sd

    default = sd.default.device[0]
    inputs = [
        (i, device)
        for i, device in enumerate(sd.query_devices())
        if device["max_input_channels"] > 0
    ]
    if not inputs:
        raise RuntimeError(message("no_microphones"))
    for index, device in inputs:
        print(f"{'*' if index == default else ' '} {index}: {device['name']}")
    print("* " + message("default_input"))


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
