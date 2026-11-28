#!/usr/bin/env python3
"""Speak the native host protocol with synthetic input and observable playback acknowledgements."""

import json
import struct
import sys
import threading
import time
from pathlib import Path

output_lock = threading.Lock()


def send(kind: int, data: bytes) -> None:
    """Keep capture packets and output acknowledgements atomic on the shared pipe."""
    with output_lock:
        sys.stdout.buffer.write(struct.pack("<IB", len(data) + 1, kind) + data)
        sys.stdout.buffer.flush()


def event(name: str, **fields: object) -> None:
    """Emit a native control event."""
    send(4, json.dumps({"event": name, **fields}).encode())


def input_frames(done: threading.Event) -> None:
    """Emit one wake marker, voiced samples and silence once the terminal is listening."""
    sequence = 0
    while not done.wait(0.012):
        if not Path("start-input").exists():
            continue
        sequence += 1
        sample = 30000 if sequence == 1 else 4096 if sequence <= 12 else 0
        send(
            3,
            struct.pack("<QQQ", 1, sequence, time.monotonic_ns())
            + struct.pack("<h", sample) * 1280,
        )


def main() -> None:
    """Serve the real worker's audio requests until it closes or explicitly shuts down."""
    done = threading.Event()
    event(
        "ready",
        generation=1,
        input_name="FixtureMic",
        output_name="FixtureSpeaker",
        waiting=False,
        aec_ready=False,
        sample_rate=16000,
        output_sample_rate=24000,
    )
    sender = threading.Thread(target=input_frames, args=(done,), daemon=True)
    sender.start()
    active = None
    started = False
    try:
        with Path("device.jsonl").open("a", encoding="utf-8", buffering=1) as log:
            while header := sys.stdin.buffer.read(4):
                packet = sys.stdin.buffer.read(struct.unpack("<I", header)[0])
                if packet[0] == 1:
                    command = json.loads(packet[1:])
                    name = command["command"]
                    if name == "shutdown":
                        break
                    turn = command.get("turn_id")
                    if name == "begin":
                        active, started = turn, False
                    if turn == active and name in ("cancel", "finish"):
                        event(
                            "cancelled" if name == "cancel" else "drained",
                            turn_id=turn,
                            played_frames=0,
                        )
                        active = None
                    print(json.dumps({"event": name, "id": turn}), file=log)
                elif packet[0] == 2 and struct.unpack("<Q", packet[1:9])[0] == active:
                    if not started and len(packet) > 9:
                        event("started", turn_id=active, played_frames=1)
                        print(json.dumps({"event": "audio", "id": active}), file=log)
                        started = True
    finally:
        done.set()
        sender.join(timeout=1)


if __name__ == "__main__":
    main()
