"""Timestamp benchmark milestones on the worker's monotonic clock, without payload text."""

import os
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import TextIO

LOCK = threading.Lock()


@lru_cache
def sink() -> TextIO:
    """Use a separate line-buffered trace for this isolated worker invocation."""
    return (Path(os.environ["XUPON_BENCH_CONTROL"]) / "events").open(
        "a", buffering=1, encoding="ascii"
    )


def mark(kind: str, value: int = 0) -> None:
    """Write fixed event names and integer counters in emission order across worker threads."""
    with LOCK:
        sink().write(f"{time.monotonic_ns()} {kind} {value}\n")
