"""Product outcomes and per-phase measurements for the four reference workloads."""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing

from benchkit.catalog import MIB
from benchkit.terminal import Session

Measures = dict[str, list[float]]


def interval(values: Measures, name: str, start: float, end: float) -> None:
    """Retain each phase observation in milliseconds and reject impossible event order."""
    if end < start:
        raise RuntimeError(f"Out-of-order boundary for {name}")
    values.setdefault(name, []).append(round((end - start) * 1000, 3))


def calendar_row(session: Session) -> str:
    """Independently check the actual committed event and author in the temporary database."""
    path = session.root / "data/xupon.sqlite3"
    if not path.is_file():
        path = session.root / "data/calendar/calendar.sqlite3"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT id, date, title, author_id FROM events").fetchall()
    if len(rows) != 1 or rows[0][1:] != (
        "2035-01-08",
        "Benchmark appointment",
        "benchmark",
    ):
        raise RuntimeError("Expected one calendar event owned by the reference speaker")
    return str(rows[0][0])


def cycle(s: Session, values: Measures, *, interrupt: bool, retry: bool) -> None:
    """Drive one real turn and observe the database and output device independently of reply text."""
    keys = (
        "wake",
        "stt",
        "route",
        "dispatch",
        "commit",
        "output_start",
        "speech_end",
        "retry_done",
        "voice_done",
        "voice_cancelled",
        "output_interrupted",
        "output_drained",
    )
    before = {k: len(s.events[k]) for k in keys}
    s.stimulate()
    _, turn = s.wait("wake", before["wake"])
    speech, _ = s.wait("speech_end", before["speech_end"])
    stt, stt_id = s.wait("stt", before["stt"])
    route, _ = s.wait("route", before["route"])
    commit, _ = s.wait("commit", before["commit"])
    play, _ = s.wait("output_start", before["output_start"])
    if stt_id != turn:
        raise RuntimeError("Transcription belonged to another activation")
    for key, left, right in (
        ("speech_to_stt_ms", speech, stt),
        ("stt_to_route_ms", stt, route),
        ("route_to_commit_ms", route, commit),
        ("commit_to_play_ms", commit, play),
        ("speech_to_play_ms", speech, play),
    ):
        interval(values, key, left, right)
    original = calendar_row(s)
    if interrupt:
        # Allow the terminal to consume the worker's playing event before sending Space.
        s.listen(0.2)
        pressed = s.key(b" ")
        stopped, _ = s.wait("output_interrupted", before["output_interrupted"])
        interval(values, "interrupt_ms", pressed, stopped)
        _, finished = s.wait("voice_cancelled", before["voice_cancelled"])
    else:
        s.wait("output_drained", before["output_drained"])
        _, finished = s.wait("voice_done", before["voice_done"])
    if retry:
        s.wait("retry_done", before["retry_done"])
    if (
        finished != turn
        or calendar_row(s) != original
        or len(s.events["dispatch"]) != before["dispatch"] + 1
    ):
        raise RuntimeError(
            "Unexpected owner, duplicate dispatch or changed calendar row"
        )
    if len(s.events["output_start"]) != before["output_start"] + 1:
        raise RuntimeError("Reply audio started more than once")


def exercise(s: Session, case: str, short: bool, values: Measures) -> None:
    """Execute the named workload with shorter dwell times only in the explicitly marked smoke profile."""
    ready, _ = s.wait("ready", timeout=120)
    services, _ = s.wait("services_ready")
    frame, _ = s.wait("first_frame")
    interval(values, "ready_ms", s.started, max(ready, services, frame))
    s.peak_window = s.groups.phase_counter()
    beginning = len(s.samples)
    start_cpu = s.groups.sample(s.started)
    s.samples.append(start_cpu)
    gap_index = len(s.gaps)
    if case == "voice.idle":
        duration = 3 if short else 600
        s.listen(duration)
        if s.events["wake"]:
            raise RuntimeError("The negative listening interval activated the detector")
        if len(s.gaps) - gap_index < int(duration / 0.080) - 2:
            raise RuntimeError("Captured audio did not keep pace with real time")
        if (peak := s.phase_peak(beginning)) is not None:
            values["idle_peak_mib"] = [peak / MIB]
        gaps = s.gaps[gap_index:]
        values["frame_gap_ms"] = gaps
        # Two frame periods distinguish a stalled read from ordinary scheduling jitter.
        values["late_frames"] = [sum(v > 160 for v in gaps)]
        end_cpu = s.groups.sample(s.started)
        if (a := start_cpu["cpu_us"]) is not None and (
            b := end_cpu["cpu_us"]
        ) is not None:
            elapsed = float(end_cpu["elapsed_s"] or 0) - float(
                start_cpu["elapsed_s"] or 0
            )
            values["cpu_cores"] = [round((b - a) / 1e6 / elapsed, 4)]
        s.stimulate()
        s.wait("wake")
        s.listen(0.25)
        if len(s.events["wake"]) != 1:
            raise RuntimeError("Expected one activation after the reference call")
    if case == "voice.turn":
        cycle(s, values, interrupt=False, retry=True)
    if case == "voice.soak":
        deadline = time.monotonic() + (0 if short else 1800)
        count = 0
        while count < 2 or count % 2 or time.monotonic() < deadline:
            cycle(s, values, interrupt=count % 2 == 0, retry=False)
            s.listen(1)
            count += 1
        if len(s.events["wake"]) != count or len(s.events["output_start"]) != count:
            raise RuntimeError("Unrequested wake or playback during soak recovery")
        values["frame_gap_ms"] = s.gaps[gap_index:]
        if (a := start_cpu["app_bytes"]) is not None and (
            b := s.groups.sample(s.started)["app_bytes"]
        ) is not None:
            values["memory_growth_mib"] = [round((b - a) / MIB, 3)]
    if (
        case in ("voice.turn", "voice.soak")
        and (peak := s.phase_peak(beginning)) is not None
    ):
        values["turn_peak_mib"] = [peak / MIB]
    values["lost_frames"] = [s.lost]
    if s.lost:
        raise RuntimeError("Capture lost audio during the workload")
