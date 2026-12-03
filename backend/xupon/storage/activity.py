"""Translate production worker events into private, structured observations."""

from __future__ import annotations

import math
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Mapping

from xupon.storage import telemetry
from xupon.storage.context import ensure_turn

_activity: Activity | None = None


@dataclass
class _Turn:
    """The small set of milestones kept for the batch pipeline's open turn."""

    started: float
    marks: dict[str, float] = field(default_factory=dict)


class Activity:
    """Track activation, device transitions and batch milestones without transcript content."""

    def __init__(
        self,
        runtime: telemetry.Runtime,
        mode: str,
        answers: bool,
        voice: bool,
        detector: str,
    ) -> None:
        """Bind the selected modes and the runtime queue for this worker."""
        self.runtime = runtime
        self.batch = mode == "legacy"
        self.answers, self.voice, self.detector = answers, voice, detector
        self.score: float | None = None
        self.threshold: float | None = None
        self.device_state: dict[str, tuple[str, str]] = {}
        self.lost: dict[str, float] = {}
        self.turns: dict[int, _Turn] = {}

    def _device(self, direction: str, state: str, device: str) -> None:
        """Deduplicate device notifications and measure recovery downtime."""
        if self.device_state.get(direction) == (state, device):
            return
        if state == "lost":
            self.lost.setdefault(direction, time.monotonic())
        started = self.lost.pop(direction, None) if state == "ready" else None
        prior = self.device_state.get(direction)
        self.device_state[direction] = (state, device)
        result = (
            "recovered"
            if started is not None
            else "changed"
            if prior and state == "ready"
            else state
        )
        telemetry.record_device(
            direction,
            device,
            result,
            round((time.monotonic() - started) * 1000, 2)
            if started is not None
            else None,
        )

    def _start(self, worker_turn: int, trigger: str) -> None:
        """Create a turn and a wake record for an accepted detector activation."""
        if self.batch:
            for previous in tuple(self.turns):
                self._finish(previous, "interrupted")
            mark = "text_received" if trigger == "text" else "capture_started"
            self.turns[worker_turn] = _Turn(time.monotonic(), {mark: 0})
        now, score, threshold = time.time(), self.score, self.threshold

        def write(conn: sqlite3.Connection) -> None:
            """Persist the turn boundary and the detector readings sampled for it."""
            ident = ensure_turn(conn, self.runtime.id, worker_turn, now)
            conn.execute(
                "UPDATE turn_metrics SET started_at=?,trigger=? WHERE id=?",
                (now, trigger, ident),
            )
            if trigger == "wake":
                conn.execute(
                    "INSERT OR IGNORE INTO wake_events VALUES (?,?,?,?,?,?,?,NULL)",
                    (
                        ident,
                        self.runtime.id,
                        ident,
                        now,
                        self.detector,
                        score,
                        threshold,
                    ),
                )

        self.runtime.put(write)

    def _recognized(self, worker_turn: int, recognized: bool) -> None:
        """Annotate the wake with an observed STT result, including an empty final."""

        def write(conn: sqlite3.Connection) -> None:
            """Update the wake row only when the turn actually started from one."""
            conn.execute(
                "UPDATE wake_events SET recognized=? WHERE turn_id=?",
                (int(recognized), f"{self.runtime.id}:{worker_turn}"),
            )

        self.runtime.put(write)

    def _finish(self, worker_turn: int, outcome: str) -> None:
        """Complete a batch turn and record measured milestones."""
        if (state := self.turns.pop(worker_turn, None)) is None:
            return
        marks = state.marks
        latency = None
        if "last_user_speech" in marks and "reply_started" in marks:
            latency = max(
                0, round(marks["reply_started"] - marks["last_user_speech"], 2)
            )
        telemetry.record_metrics(worker_turn, outcome, marks, latency)

    def mark(self, worker_turn: int, mark: str, at: float | None = None) -> None:
        """Keep the earliest observation for a batch milestone."""
        if state := self.turns.get(worker_turn):
            elapsed = (time.monotonic() if at is None else at) - state.started
            state.marks.setdefault(mark, max(0, round(elapsed * 1000, 2)))

    def close(self) -> None:
        """Retire unfinished batch turns at worker shutdown."""
        for ident in tuple(self.turns):
            self._finish(ident, "interrupted")

    def observe(self, event: str, fields: Mapping[str, object]) -> None:
        """Extract only recognized fields from the worker's public event types."""
        if event == "frame":
            self.score = _number(fields.get("score"))
            return
        if event == "wake_settings":
            self.threshold = _number(fields.get("threshold"))
            return
        if event == "ready":
            device = str(fields.get("device") or "")
            self._device("input", "ready", device)
            if fields.get("model_issue"):
                telemetry.log(
                    "wake",
                    "error",
                    "model_unavailable",
                    "The wake model could not be loaded.",
                )
        elif event == "microphone_state":
            self._device(
                "input",
                "lost" if fields.get("recovering") else "ready",
                str(fields.get("device") or ""),
            )
        elif event == "pipeline_ready" and fields.get("output_device"):
            self._device("output", "ready", str(fields["output_device"]))
        elif event == "notice":
            problem = fields.get("error") is True
            telemetry.log(
                "worker",
                "error" if problem else "warning",
                "worker_notice",
                "The voice worker reported a problem.",
            )
        elif event == "speech_ready" and fields.get("issue"):
            telemetry.log(
                "speech",
                "error",
                "speech_unavailable",
                "A speech provider could not start.",
            )
        ident = fields.get("id")
        if not isinstance(ident, int) or isinstance(ident, bool):
            return
        if event == "turn_started":
            self._start(ident, str(fields.get("trigger") or "unknown"))
            return
        phase = fields.get("phase")
        if phase == "error" and event in (
            "transcription",
            "answer",
            "voice",
            "speaker",
            "research",
            "calendar",
            "weather",
            "ntfy",
        ):
            telemetry.log(
                event,
                "error",
                f"{event}_failed",
                "The operation reported an error.",
                ident,
            )
        if event == "transcription" and phase in ("done", "error"):
            self._recognized(ident, phase == "done" and bool(fields.get("text")))
        if not self.batch or ident not in self.turns:
            return
        if event == "session_reset":
            self._finish(ident, "interrupted")
            return
        aliases = {
            ("transcription", "transcribing"): "turn_end",
            ("transcription", "done"): "stt_final",
            ("answer", "generating"): "llm_started",
            ("answer", "done"): "llm_done",
            ("voice", "generating"): "tts_started",
            ("voice", "playing"): "reply_started",
            ("voice", "done"): "reply_drained",
        }
        if (
            isinstance(phase, str)
            and (metric := aliases.get((event, phase)))
            and not (
                event == "transcription" and "text_received" in self.turns[ident].marks
            )
        ):
            self.mark(ident, metric)
        if event == "transcription":
            silence = _number(fields.get("silence_ms"))
            if phase == "transcribing" and silence is not None:
                self.mark(
                    ident, "last_user_speech", time.monotonic() - max(0, silence) / 1000
                )
            if phase == "error":
                self._finish(ident, "transcription_error")
            elif phase == "done" and not fields.get("text"):
                self._finish(ident, "empty")
            elif phase == "done" and not self.answers:
                self._finish(ident, "transcription_only")
        elif event == "answer" and (
            phase == "error" or (phase == "done" and not self.voice)
        ):
            self._finish(ident, "answer_error" if phase == "error" else "done")
        elif event == "voice" and phase in ("done", "error", "cancelled"):
            self._finish(ident, str(phase))


def _number(value: object) -> float | None:
    """Accept only finite detector readings."""
    return (
        float(value)
        if isinstance(value, (int, float)) and math.isfinite(value)
        else None
    )


def activate(activity: Activity | None) -> None:
    """Select the active event projection for the listening process."""
    global _activity
    _activity = activity


def observe(event: str, fields: Mapping[str, object]) -> None:
    """Observe an existing wire event independently of the terminal channel."""
    if _activity is not None:
        _activity.observe(event, fields)


def mark(worker_turn: int, name: str, at: float) -> None:
    """Observe a batch-only stage from the component with the relevant clock."""
    if _activity is not None:
        _activity.mark(worker_turn, name, at)


def device(direction: str, state: str, name: str) -> None:
    """Record a native host device transition at its adapter boundary."""
    if _activity is not None:
        _activity._device(direction, state, name)
