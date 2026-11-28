"""Issue ordered voice IDs in the existing 32-hex snapshot format."""

import re
from hashlib import blake2s
from secrets import compare_digest, token_bytes
from threading import Lock

_key = token_bytes(32)
_hex_id = re.compile(r"[0-9a-f]{32}")
_numbers = iter(range(1, 1 << 48))
_lock = Lock()


def _tag(serial: str) -> str:
    """Keep IDs unpredictable and distinguish this worker's sequence from arbitrary caller IDs."""
    return blake2s(serial.encode("ascii"), key=_key, digest_size=10).hexdigest()


def issue_id() -> str:
    """Mint a 48-bit sequence plus an 80-bit worker-specific tag within the existing format."""
    with _lock:
        serial = f"{next(_numbers):012x}"
    return serial + _tag(serial)


def sequence(identifier: str) -> int | None:
    """Trust order only for IDs minted by this worker. Restored and external IDs remain opaque."""
    if not _hex_id.fullmatch(identifier):
        return None
    serial = identifier[:12]
    if not compare_digest(identifier[12:], _tag(serial)):
        return None
    return int(serial, 16)
