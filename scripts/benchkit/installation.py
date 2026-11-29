"""Prepare an isolated public installation and identify the measured binary, models and host."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import platform
import runpy
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from benchkit.artifacts import Build
from benchkit.catalog import ASSETS, FIXTURES, ROOT, digest
from benchkit.resources import board_model, keyed

MODELS = (
    "hey_jarvis_v0.1.onnx",
    "melspectrogram.onnx",
    "embedding_model.onnx",
    "silero_vad.onnx",
    "smart-turn-v3.2-cpu.onnx",
)


def prepare(root: Path, tree: Path, model_dir: Path) -> None:
    """Create an English/UTC household with the public model set and one synthetic speaker."""
    for name in MODELS:
        if not (model_dir / name).is_file():
            raise ValueError(
                f"Missing {name}. Run scripts/download-models.py --test-model in the benchmark checkout"
            )
    (root / "models").mkdir()
    for name in MODELS:
        (root / "models" / name).symlink_to((model_dir / name).resolve())
    config = root / "config"
    config.mkdir()
    for name in ("providers", "research", "regional"):
        shutil.copy(tree / f"config/{name}.example.json", config / f"{name}.json")
    shutil.copy(tree / "config/pipeline.json", config)
    people = root / "data/people"
    people.mkdir(parents=True)
    profile = {
        "id": "benchmark",
        "name": "Benchmark",
        "version": 2,
        "speaker_ids": ["BenchmarkVoice"],
        "notifications": {"topic": "xupon-benchmark-000001", "status": "confirmed"},
    }
    (people / "benchmark.md").write_text(
        "---\n" + json.dumps(profile) + "\n---\n# Benchmark\n"
    )
    launcher = root / "bench-python"
    launcher.write_text(
        '#!/bin/sh\nif [ "$3" = xupon.bootstrap.worker ]; then\nexec '
        + shlex.join([sys.executable, str(ROOT / "scripts/bench-worker.py")])
        + f' "$@"\nfi\nexec {shlex.quote(sys.executable)} "$@"\n'
    )
    launcher.chmod(0o700)


def environment(root: Path, control: Path, case: str, audio: str) -> dict[str, str]:
    """Keep credentials and developer settings outside the measured household."""
    allowed = ["PATH", "LD_LIBRARY_PATH", "LANG", "LC_ALL"]
    if audio == "physical":
        allowed += ["XDG_RUNTIME_DIR", "PULSE_SERVER", "ALSA_CONFIG_PATH"]
    env = {key: os.environ[key] for key in allowed if key in os.environ}
    env.update(
        HOME=str(root),
        XUPON_ROOT=str(root),
        XUPON_BENCH_CONTROL=str(control),
        XUPON_BENCH_CASE=case,
        XUPON_BENCH_AUDIO=audio,
        TERM="xterm-256color",
        XUPON_UI_LANGUAGE="en",
        XUPON_SPEECH_LANGUAGE="en-US",
        XUPON_TIMEZONE="UTC",
        XUPON_HOLIDAY_REGION="US",
        TZ="UTC",
        PYTHONNOUSERSITE="1",
    )
    return env


def harness_sources() -> list[Path]:
    """Identify the exact collector, instrumentation and contract that defined a run."""
    return [
        *sorted((ROOT / "scripts/benchkit").glob("*.py")),
        *(
            ROOT / "scripts" / name
            for name in ("bench.py", "bench-worker.py", "bench-stimulus.py", "bench.sh")
        ),
        ROOT / "benchmarks/voice.toml",
        ROOT / "benchmarks/report.schema.json",
    ]


def harness_stamp() -> list[tuple[Path, int, int, int]]:
    """Detect in-place edits during long runs using metadata without warming product or model pages."""
    stamps = []
    for path in harness_sources():
        info = path.stat()
        stamps.append((path, info.st_ino, info.st_size, info.st_mtime_ns))
    return stamps


def fingerprint(
    tree: Path, build: Build, model_dir: Path, audio: str
) -> tuple[dict[str, object], dict[str, object]]:
    """Inspect caches and hashes after measurement to preserve post-reboot startup semantics."""
    hashes = {name: digest(model_dir / name) for name in MODELS}
    expected = runpy.run_path(str(ROOT / "scripts/download-models.py"))["HASHES"]
    if any(hashes[k] != expected[k] for k in hashes) or any(
        digest(ASSETS / k) != h for k, h in FIXTURES.items()
    ):
        raise ValueError("Public model or reference PCM checksum mismatch")
    harness = hashlib.sha256(
        "".join(digest(p) for p in harness_sources()).encode()
    ).hexdigest()
    deps = sorted(
        (str(d.metadata["Name"]), d.version) for d in importlib.metadata.distributions()
    )
    settings = {
        p: digest(tree / "config" / p)
        for p in (
            "providers.example.json",
            "research.example.json",
            "regional.example.json",
            "pipeline.json",
        )
    }
    build.verify()
    revision = {
        "commit": build.commit,
        "dirty": build.dirty,
        "binary_sha256": build.sha256,
    }
    cpu = Path("/proc/cpuinfo").read_text()
    cpu_model = next(
        (
            line.partition(":")[2].strip()
            for line in cpu.splitlines()
            if line.startswith(("model name", "CPU part"))
        ),
        "unknown",
    )
    machine = Path("/etc/machine-id")
    host = (
        hashlib.sha256(machine.read_bytes()).hexdigest()[:16]
        if machine.is_file()
        else "unavailable"
    )
    governor = Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor")
    sound: dict[str, str] = {}
    if audio == "physical":
        import sounddevice as sd

        for kind in ("input", "output"):
            try:
                device = sd.query_devices(kind=kind)
            except sd.PortAudioError as exc:
                raise ValueError(
                    f"Cannot identify the physical {kind} used during the run"
                ) from exc
            description = (
                f"{device['name']}|{device['default_samplerate']}|{device['hostapi']}"
            )
            sound["portaudio_" + kind] = hashlib.sha256(
                description.encode()
            ).hexdigest()[:16]
        for endpoint in ("source", "sink"):
            try:
                device = subprocess.check_output(
                    ["pactl", "get-default-" + endpoint],
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                ).strip()
            except (OSError, subprocess.SubprocessError):
                sound[endpoint] = "unavailable"
            else:
                sound[endpoint] = hashlib.sha256(device).hexdigest()[:16]
    profile = {
        "arch": platform.machine(),
        "cpu_model": cpu_model,
        "cpus": len(os.sched_getaffinity(0)),
        "ram_kib": keyed(Path("/proc/meminfo"), "MemTotal"),
        "governor": governor.read_text().strip()
        if governor.exists()
        else "unavailable",
        "audio": audio,
        "default_audio_devices": sound,
        "board": board_model(),
        "host_id": host,
        "os": platform.freedesktop_os_release()["PRETTY_NAME"],
        "kernel": platform.release(),
        "python": platform.python_version(),
        "dependencies": dict(deps),
        "models": hashes,
        "stimuli": FIXTURES,
        "settings": settings,
        "requirements_sha256": digest(tree / "backend/requirements.txt"),
        "harness": harness,
    }
    return revision, profile


def footprint(binary: Path, model_dir: Path) -> dict[str, int]:
    """Report allocated disk KiB for release binary, measured venv and the five public models."""
    if sys.prefix == sys.base_prefix:
        raise ValueError(
            "Use the runtime virtual environment to measure installation size"
        )
    groups = {
        "terminal": [binary],
        "models": [model_dir / name for name in MODELS],
        "venv": [Path(sys.prefix)],
    }
    if Path(sys.base_prefix).resolve() == (ROOT / "python").resolve():
        groups["portable_python"] = [Path(sys.base_prefix)]
        if (ROOT / "lib").is_dir():
            groups["native_libraries"] = [ROOT / "lib"]
    result = {}
    for name, files in groups.items():
        lines = subprocess.check_output(
            ["du", "-sk", "--", *files], text=True
        ).splitlines()
        result[name] = sum(int(line.split("\t", 1)[0]) for line in lines)
    return result
