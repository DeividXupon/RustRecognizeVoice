"""Synthetic fixtures for speakers scenarios."""

import json
import time


PCM = b"\x01\x00" * 16000


CONFIG = {"enabled": True, "speaker_ids": ["locutor-teste"]}


def transcript(*ids):
    return {
        "words": [{"type": "word", "text": "Olá", "speaker_id": value} for value in ids]
    }


def response(mock, payload=None, status=200):
    http = mock.return_value.__enter__.return_value
    http.status_code = status
    http.iter_content.return_value = [
        json.dumps(
            payload if payload is not None else transcript("locutor-teste")
        ).encode()
    ]
    return http


def wait_until(check):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.005)
    return bool(check())
