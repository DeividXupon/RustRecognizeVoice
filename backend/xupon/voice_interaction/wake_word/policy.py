"""Accept a wake-word crossing once and rearm only after the score drops below threshold."""
import math
import time
from collections.abc import Callable
from typing import Protocol


class SettingsPublisher(Protocol):
    """Publish live detector sensitivity and progress to the terminal."""
    def __call__(self, event: str, *, threshold: float, confirm_frames: int, progress: int) -> None:
        """Deliver one settings event with its current fields."""
        ...


class WakePolicy:
    """Require consecutive scores, a released threshold and an elapsed cooldown before retriggering."""
    def __init__(self, threshold: float, confirm_frames: int, cooldown_ms: int,
                 publish: SettingsPublisher, clock: Callable[[], float] = time.monotonic) -> None:
        """Validate threshold and frame count and convert the cooldown from milliseconds to monotonic seconds."""
        if not 0 < threshold <= 1 or not 1 <= confirm_frames <= 25 or cooldown_ms < 0:
            raise ValueError("Invalid wake-word settings")
        self.threshold = threshold
        self.confirm_frames = confirm_frames
        self.cooldown = cooldown_ms / 1000
        self.publish = publish
        self.clock = clock
        self.last_trigger = -math.inf
        self.progress = 0
        self.armed = True

    def settings(self) -> None:
        """Publish the current threshold, consecutive-frame requirement and progress."""
        self.publish("wake_settings", threshold=self.threshold, confirm_frames=self.confirm_frames,
                     progress=self.progress)

    def reset(self) -> None:
        """Discard partial confirmation progress after a discontinuity."""
        if self.progress:
            self.progress = 0
            self.settings()

    def adjust(self, increase: bool) -> None:
        """Adjust sensitivity in hundredths and clear partial evidence collected under the old threshold."""
        candidate = (min(1.0, self.threshold + 0.01) if increase
                     else min(self.threshold, max(0.01, self.threshold - 0.01)))
        if candidate != self.threshold:
            self.threshold = math.floor(candidate * 1_000_000 + 0.5) / 1_000_000
        self.progress = 0
        self.settings()

    def update(self, score: float | None) -> bool:
        """Consume one classifier frame and report whether to start a turn.

        Args:
            score: Probability in [0, 1]. A missing or invalid score clears
                partial confirmation without rearming a previous activation.

        Returns:
            True on the last required consecutive frame at or above threshold.
            A crossing during cooldown consumes the edge. A fresh score below
            threshold is required before a sustained sound can trigger again.
        """
        if score is None or not math.isfinite(score) or not 0 <= score <= 1:
            self.reset()
            return False
        if score < self.threshold:
            self.armed = True
            self.reset()
            return False
        now = self.clock()
        if not self.armed or now - self.last_trigger < self.cooldown:
            self.armed = False
            self.reset()
            return False
        if self.progress + 1 < self.confirm_frames:
            self.progress += 1
            self.settings()
            return False
        self.last_trigger = now
        self.armed = False
        self.reset()
        return True
