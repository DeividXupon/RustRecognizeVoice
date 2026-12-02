"""Persist conversation context and retain completed turns until the configured deadline.

Only an accepted question extends the deadline. Closing capture or generating a reply preserves
the expiry. A background writer persists the latest pending snapshot outside the microphone loop.
"""

import json
import math
import os
import sqlite3
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import cast

from xupon.bootstrap.regional import message as localized
from xupon.conversation.identifiers import issue_id
from xupon.conversation.ports import HistoryItem
from xupon.conversation.reset import (
    requests_new_conversation as requests_new_conversation,
)
from xupon.storage import context, telemetry
from xupon.storage.context import SCHEMA_VERSION
from xupon.storage.context import SESSION_ID as _SESSION_ID
from xupon.storage.context import finite as _number
from xupon.storage.database import Database, current

CLOSE_TIMEOUT_S = 1.0
DEFAULT_CONTEXT_MINUTES = 15


def from_config(
    config: object, clock: Callable[[], float] = time.time
) -> "ConversationMemory":
    """Build memory with independently configured initial and extension durations."""
    if not isinstance(config, dict):
        raise ValueError(localized("memory.check_the_conversation_context_settings"))
    path = config.get("conversation_file", "data/conversation.json")
    initial = config.get("conversation_initial_minutes", DEFAULT_CONTEXT_MINUTES)
    extension = config.get("conversation_extension_minutes", DEFAULT_CONTEXT_MINUTES)
    if (
        path is not None
        and (not isinstance(path, str) or not path.strip())
        or not _number(initial)
        or initial <= 0
        or not _number(extension)
        or extension <= 0
    ):
        raise ValueError(localized("memory.check_the_conversation_context_settings"))
    return ConversationMemory(
        path=path,
        database=current() if path is not None else None,
        clock=clock,
        initial_seconds=initial * 60,
        extension_seconds=extension * 60,
    )


class ConversationMemory:
    """Keep turns ordered and time-limited, persisting snapshots outside the microphone thread."""

    def __init__(
        self,
        path: str | Path | None = None,
        clock: Callable[[], float] = time.time,
        initial_seconds: float = DEFAULT_CONTEXT_MINUTES * 60,
        extension_seconds: float = DEFAULT_CONTEXT_MINUTES * 60,
        *,
        database: Database | None = None,
    ) -> None:
        """Validate durations and restore any compatible unexpired session from disk."""
        if (
            not _number(initial_seconds)
            or initial_seconds <= 0
            or not _number(extension_seconds)
            or extension_seconds <= 0
        ):
            raise ValueError(localized("memory.context_durations_must_be_positive_and"))
        self.database = database
        self.path = (
            Path(path).expanduser() if path is not None and database is None else None
        )
        self._refs: dict[str, tuple[str, int]] = {}
        self._searches: dict[str, tuple[context.Search, ...]] = {}
        self._interrupted: set[str] = set()
        self.clock = clock
        self.initial_seconds = initial_seconds
        self.extension_seconds = extension_seconds
        self.records: list[dict[str, str]] = []
        self.session_id = ""
        self.started_at: float | None = None
        self.expires_at: float | None = None
        self._load_issue = self._write_issue = self._close_issue = ""
        self._condition = threading.Condition()
        self.on_expire: Callable[[], None] | None = None
        self._pending: dict[str, object] | None = None
        self._closing = self._closed = False
        self._thread: threading.Thread | None = None
        if self.path is not None or self.database is not None:
            self._load()

    @property
    def issue(self) -> str:
        """Return the latest display-safe persistence diagnostic."""
        return self._close_issue or self._write_issue or self._load_issue

    @property
    def active_session_id(self) -> str:
        """A final transcript can arrive between polls at the session deadline."""
        self.expire()
        return self.session_id

    def _now(self) -> float:
        """Read the configured clock and reject invalid time values."""
        now = self.clock()
        if not _number(now) or now < 0:
            raise ValueError(
                localized("memory.invalid_clock_value_for_context_expiration")
            )
        return now

    def _load(self) -> None:
        """Validate the saved schema and recover a session only within its expiry."""
        try:
            if self.database is not None:
                snapshot = context.load(self.database, self._now())
                context.announce(snapshot)
            elif self.path is not None:
                snapshot = context.validate_snapshot(
                    json.loads(self.path.read_text(encoding="utf-8"))
                )
            else:
                return
            self.session_id = snapshot["session_id"]
            self.started_at, self.expires_at = (
                snapshot["started_at"],
                snapshot["expires_at"],
            )
            self.records = snapshot["records"]
            self.expire()
        except FileNotFoundError:
            return
        except (
            OSError,
            UnicodeError,
            ValueError,
            TypeError,
            RecursionError,
            sqlite3.Error,
        ):
            self.records = []
            self.session_id = ""
            self.started_at = self.expires_at = None
            self._load_issue = localized("memory.saved_context_could_not_be_restored")

    def _messages(self, *, include_turn_ids: bool = False) -> list[HistoryItem]:
        """Convert stored question/answer records into model roles while respecting incomplete turns."""
        messages: list[HistoryItem] = []
        for record in self.records:
            user: HistoryItem = {"role": "user", "text": record["question"]}
            reply: HistoryItem = {"role": "model", "text": record["answer"]}
            if include_turn_ids:
                user["turn_id"] = reply["turn_id"] = record["id"]
            messages.append(user)
            if record["answer"].strip():
                messages.append(reply)
        return messages

    def begin(
        self,
        question: str,
        *,
        automatic_reset: bool = True,
        worker_turn: int | None = None,
        include_turn_ids: bool = False,
    ) -> tuple[str, list[HistoryItem]]:
        """Registra a pergunta e devolve o histórico anterior junto de um token."""
        if self._closed:
            raise RuntimeError(localized("memory.conversation_memory_is_closed"))
        if not isinstance(question, str) or not question.strip():
            raise ValueError(localized("memory.the_question_must_contain_text"))
        now = self._now()
        self._expire(now)
        if automatic_reset and requests_new_conversation(question):
            self.reset()
        history = self._messages(include_turn_ids=include_turn_ids)
        deadline = (
            now + self.initial_seconds
            if self.expires_at is None
            else max(self.expires_at, now + self.extension_seconds)
        )
        if not _number(deadline):
            raise ValueError(
                localized("memory.the_context_expiration_exceeds_the_allowed")
            )
        if not self.session_id:
            self.session_id = issue_id()
            self.started_at = now
        self.expires_at = deadline
        token = self.session_id + ":" + issue_id()
        self.records.append(dict(id=token, question=question.strip(), answer=""))
        if (
            self.database is not None
            and worker_turn is not None
            and (ref := telemetry.link(worker_turn))
        ):
            self._refs[token] = ref
        self._queue_snapshot()
        return token, history

    def active_turn(self, token: str | None) -> bool:
        """Test ownership before updating the latest question's answer."""
        return (
            not self._closed
            and not self.expire()
            and bool(self.records)
            and self.records[-1]["id"] == token
        )

    def restart_turn(self, token: str | None, session_id: str) -> str | None:
        """Move the active request into a fresh session after a routed reset decision."""
        if (
            not self.active_turn(token)
            or token is None
            or not _SESSION_ID.fullmatch(session_id)
            or session_id == self.session_id
        ):
            return None
        now = self._now()
        record = self.records[-1]
        new_token = session_id + ":" + token.rsplit(":", 1)[-1]
        self.session_id, self.started_at = session_id, now
        self.expires_at = now + self.initial_seconds
        self.records = [dict(record, id=new_token)]
        ref = self._refs.get(token)
        self._refs = {new_token: ref} if ref is not None else {}
        self._searches.clear()
        self._interrupted.clear()
        self._queue_snapshot()
        return new_token

    def update(
        self, token: str | None, answer: str, *, interrupted: bool = False
    ) -> bool:
        """Update only the current session’s answer and preserve its original expiry."""
        if self._closed:
            return False
        if not isinstance(answer, str):
            raise ValueError(localized("memory.the_reply_must_be_text"))
        self.expire()
        if (
            not isinstance(token, str)
            or not token.startswith(self.session_id + ":")
            or not self.session_id
        ):
            return False
        for record in reversed(self.records):
            if record["id"] == token:
                changed = record["answer"] != answer
                record["answer"] = answer
                if (
                    self.database is not None
                    and interrupted
                    and token not in self._interrupted
                ):
                    changed = True
                    self._interrupted.add(token)
                if changed:
                    self._queue_snapshot()
                return True
        return False

    def note_sources(
        self, token: str | None, payload: object, tool_id: str | None
    ) -> None:
        """Persist citations with the live turn so context expiry also removes its links."""
        if self.database is None or token is None or not self.active_turn(token):
            return
        result = context.search_sources(payload, tool_id)
        if result is not None:
            previous = self._searches.get(token, ())
            if result.tool_id is None or all(
                item.tool_id != result.tool_id for item in previous
            ):
                self._searches[token] = (*previous, result)
                self._queue_snapshot()

    def reset(self) -> None:
        """Discard the session and invalidate old tokens so late replies cannot repopulate memory."""
        if self._closed:
            raise RuntimeError(localized("memory.conversation_memory_is_closed"))
        self.records = []
        self.session_id = ""
        self.started_at = self.expires_at = None
        self._refs.clear()
        self._searches.clear()
        self._interrupted.clear()
        self._queue_snapshot()

    def _expire(self, now: float) -> bool:
        """Clear expired state and notify interested tools of the abandoned session."""
        if self.expires_at is None or now < self.expires_at:
            return False
        self.reset()
        if self.on_expire is not None:
            self.on_expire()
        return True

    def expire(self) -> bool:
        """Check the deadline and report whether a session was retired."""
        return self._expire(self._now())

    @property
    def remaining_seconds(self) -> int:
        """Return the nonnegative time left before the current context expires."""
        now = self._now()
        self._expire(now)
        return (
            max(0, math.ceil(self.expires_at - now))
            if self.expires_at is not None
            else 0
        )

    def _queue_snapshot(self) -> None:
        """Hand the newest consistent snapshot to the asynchronous writer."""
        if (self.path is None and self.database is None) or self._closed:
            return
        # Strings are immutable. Copy the records to isolate mutable state from the writer thread.
        content = context.Snapshot(
            version=SCHEMA_VERSION,
            session_id=self.session_id,
            started_at=self.started_at,
            expires_at=self.expires_at,
            records=[dict(record) for record in self.records],
        )
        snapshot: dict[str, object] = dict(content)
        if self.database is not None:
            context.announce(content)
            snapshot.update(
                refs=self._refs.copy(),
                searches=self._searches.copy(),
                interrupted=self._interrupted.copy(),
            )
        with self._condition:
            self._pending = snapshot
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._writer, name="xupon-context", daemon=True
                )
                self._thread.start()
            self._condition.notify()

    def _writer(self) -> None:
        """Persist pending snapshots in order and drain the final update at shutdown."""
        while True:
            with self._condition:
                while self._pending is None and not self._closing:
                    self._condition.wait()
                if self._pending is None:
                    return
                snapshot, self._pending = self._pending, None
            try:
                self._write_snapshot(snapshot)
            except (
                OSError,
                UnicodeError,
                ValueError,
                TypeError,
                RecursionError,
                sqlite3.Error,
            ):
                self._write_issue = localized(
                    "memory.unable_to_save_conversation_context_it"
                )
            else:
                self._write_issue = ""

    def _write_snapshot(self, snapshot: dict[str, object]) -> None:
        """Commit one SQLite snapshot or atomically replace an explicit legacy file."""
        if self.database is not None:
            with self.database.transaction() as conn:
                content = cast(context.Snapshot, snapshot)
                if not context.latest(content):
                    return
                context.save(
                    conn,
                    content,
                    self._now(),
                    cast(dict[str, tuple[str, int]], snapshot["refs"]),
                    cast(dict[str, tuple[context.Search, ...]], snapshot["searches"]),
                    cast(set[str], snapshot["interrupted"]),
                )
            return
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor: int | None
        descriptor, temporary = tempfile.mkstemp(
            prefix="." + self.path.name + ".", suffix=".tmp", dir=self.path.parent
        )
        try:
            os.chmod(temporary, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                descriptor = None
                json.dump(
                    snapshot,
                    output,
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                )
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.path)
        finally:
            if descriptor is not None:
                os.close(descriptor)
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass

    def close(self) -> None:
        """Stop accepting updates and give the writer time to flush the last snapshot."""
        if not self._closed:
            self.expire()
            self._closed = True
            with self._condition:
                self._closing = True
                self._condition.notify()
        if self._thread is not None:
            self._thread.join(timeout=CLOSE_TIMEOUT_S)
            if self._thread.is_alive():
                self._close_issue = localized(
                    "memory.context_storage_did_not_finish_before"
                )
            else:
                self._close_issue = ""
