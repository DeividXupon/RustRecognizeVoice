"""Remember admission exactly while bounding worker memory for native and opaque identifiers."""

import sqlite3

from xupon.conversation.identifiers import sequence

# Thirty-two recent voice turns preserve useful retry responses well beyond a single interaction.
# The same small threshold keeps ordinary compatibility callers off disk.
RECEIPTS = 32


class ReplayFence:
    """Admit each ID under the routing lock. Ordered traffic needs just one integer."""

    def __init__(self) -> None:
        """Start empty and defer SQLite allocation until opaque IDs exceed the memory budget."""
        self._highest = 0
        self._opaque: set[bytes] = set()
        self._spill: sqlite3.Connection | None = None

    def claim(self, key: str) -> bool:
        """Claim a new ID before any effect. Late ordered IDs and exact opaque duplicates fail."""
        ordinal = sequence(key)
        if ordinal is not None:
            if ordinal <= self._highest:
                return False
            self._highest = ordinal
            return True

        encoded = key.encode("utf-8", errors="surrogatepass")
        if self._spill is None:
            if encoded in self._opaque:
                return False
            if len(self._opaque) < RECEIPTS:
                self._opaque.add(encoded)
                return True
            self._spill = self._open_spill()
            self._opaque.clear()
        return (
            self._spill.execute(
                "INSERT OR IGNORE INTO claimed VALUES (?)", (encoded,)
            ).rowcount
            == 1
        )

    def _open_spill(self) -> sqlite3.Connection:
        """Copy exact opaque IDs before releasing RAM. SQLite deletes the private file on close."""
        db = sqlite3.connect("", isolation_level=None, check_same_thread=False)
        try:
            db.execute("PRAGMA cache_size = -64")  # KiB for this compatibility table.
            db.execute("CREATE TABLE claimed (id BLOB PRIMARY KEY) WITHOUT ROWID")
            db.executemany(
                "INSERT INTO claimed VALUES (?)", ((key,) for key in self._opaque)
            )
        except BaseException:
            db.close()
            raise
        return db

    def clear(self) -> None:
        """Drop membership when its scope ends, including any temporary SQLite storage."""
        if self._spill is not None:
            self._spill.close()
            self._spill = None
        self._opaque.clear()
        self._highest = 0
