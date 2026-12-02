"""Keep a routing window and single-use turn IDs within one active voice session."""

from asyncio import CancelledError
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from threading import RLock

from xupon.conversation.identifiers import issue_id, sequence
from xupon.conversation.routing.contracts import (
    RECENT_RECORD_LIMIT,
    RouteStep,
    TopicNote,
)
from xupon.conversation.routing.replay import RECEIPTS, ReplayFence
from xupon.conversation.routing.steps import Prepared
from xupon.conversation.routing.summary import SessionSummary, visible_to
from xupon.storage import telemetry
from xupon.storage.session_history import load_topics


@dataclass(slots=True)
class Pending:
    """Retain the route, owner and missing slot needed to resume a single clarification."""

    record: dict[str, object]
    owner: str
    tail: tuple[RouteStep, ...]
    boolean_slot: str = ""
    known_arguments: dict[str, object] = field(default_factory=dict)
    challenge_key: str = ""
    prepared: tuple[Prepared, ...] = ()
    search_options: tuple[tuple[str, str], ...] = ()


@dataclass(slots=True)
class Lease:
    """Identify one turn and generation so a late callback cannot affect its successor."""

    session: str
    turn: str
    # Claim a position before entering an executor. A cancelled or timed-out request may
    # already have reached the device even when no acknowledgement came back.
    dispatched: set[int] = field(default_factory=set)
    acknowledged: set[int] = field(default_factory=set)
    active: bool = True
    completed: bool = False
    uncertain: bool = False
    expired: bool = False


class RoutingState:
    """Bound session-local route history and enforce ownership of pending work."""

    def __init__(self, limit: int) -> None:
        """Configure the retained history length and initialize turn ownership."""
        if not 0 <= limit <= RECENT_RECORD_LIMIT:
            raise ValueError(
                f"Routing context supports up to {RECENT_RECORD_LIMIT} records"
            )
        self.limit = limit
        self.lock = RLock()
        self.session = ""
        self._sessions = ReplayFence()
        self._turns = ReplayFence()
        self._closed = False
        self.lease: Lease | None = None
        self.seen: OrderedDict[str, Lease] = OrderedDict()
        self.records: deque[tuple[str | None, dict[str, object]]] = deque(maxlen=limit)
        self.pending: Pending | None = None
        self.summary = SessionSummary()

    def reset(self) -> None:
        """Clear pending clarifications, recorded outcomes and dispatch ownership."""
        with self.lock:
            if self.lease:
                self.lease.active = False
            self.lease = None
            self.session = ""
            self.records.clear()
            self.summary.clear()
            self.pending = None
            self.seen.clear()
            self._turns.clear()

    def close(self) -> None:
        """Retire the coordinator permanently and release any opaque-ID storage."""
        with self.lock:
            self._closed = True
            self.reset()
            self._sessions.clear()

    def _remember(self, key: str, lease: Lease) -> None:
        """Keep recent outcomes for replies. Admission remains protected after eviction."""
        self.seen[key] = lease
        if len(self.seen) > RECEIPTS:
            self.seen.popitem(last=False)

    def begin(self, session: str | None, turn: str | int | None) -> tuple[Lease, bool]:
        """Claim a turn in the requested session and identify repeated work."""
        with self.lock:
            key = str(turn) if turn is not None else issue_id()
            prefix, separator, suffix = key.rpartition(":")
            ordinal = sequence(suffix)
            qualified = bool(separator) and ordinal is not None
            if not session:
                # An explicit anonymous turn gets a single-turn scope, so its retry also deduplicates.
                session = key if ordinal is not None else f"anonymous:{key}"
                if qualified:
                    session = prefix
            if self._closed or not session or (qualified and prefix != session):
                return Lease(session, key, active=False, expired=True), False
            if self.session != session:
                if not self._sessions.claim(session):
                    return Lease(session, key, active=False, expired=True), False
                self.reset()
                self.session = session
                if self.limit and (storage := telemetry.active()) is not None:
                    self.summary.restore(load_topics(storage.database, session))
            admission = suffix if qualified else key
            if admission in self.seen:
                return self.seen[admission], False
            if not self._turns.claim(admission):
                return Lease(session, key, active=False, expired=True), False
            if self.lease:
                self.lease.active = False
            active = Lease(session, key)
            self._remember(admission, active)
            self.lease = active
            return active, True

    def rotate(self, lease: Lease) -> str:
        """Rotate session ownership after a conversation reset."""
        with self.lock:
            if self.lease is not lease or not lease.active:
                raise CancelledError
            prior = lease.session
            new = issue_id()
            if not self._sessions.claim(new):
                raise RuntimeError("Could not claim a fresh routing session")
            self.session = lease.session = new
            self.records.clear()
            self.summary.clear()
            self.pending = None
            self._turns.clear()
            self.seen.clear()
            original = lease.turn
            if original.startswith(prior + ":"):
                lease.turn = new + original[len(prior) :]
            _, separator, suffix = lease.turn.rpartition(":")
            keys = [original]
            if separator and sequence(suffix) is not None:
                # ConversationMemory.restart_turn preserves this suffix on every rotation.
                keys = [suffix]
            elif original != lease.turn:
                keys.append(lease.turn)
            for key in keys:
                self._turns.claim(key)
                self._remember(key, lease)
            return self.session

    def context(self, owner: str) -> tuple[dict[str, object], ...]:
        """Return a snapshot restricted to the requested owner."""
        with self.lock:
            records = [
                record for scope, record in self.records if visible_to(scope, owner)
            ]
            if self.pending and (not self.pending.owner or self.pending.owner == owner):
                records.append(self.pending.record)
            return tuple(records[-self.limit :]) if self.limit else ()

    def current_pending(self, lease: Lease) -> Pending | None:
        """Read a pending clarification only for a valid lease."""
        with self.lock:
            return self.pending if lease.active else None

    def session_summary(self, lease: Lease, owner: str) -> str:
        """Read the active turn's topic summary with the requested speaker scope."""
        with self.lock:
            return self.summary.text(owner) if lease.active else ""

    def take_pending(self, lease: Lease) -> Pending | None:
        """Consume a pending clarification at most once."""
        with self.lock:
            if not lease.active:
                return None
            pending, self.pending = self.pending, None
            return pending

    def ask(self, lease: Lease, pending: Pending) -> None:
        """Retain the clarification only while the caller owns this generation."""
        with self.lock:
            if lease.active:
                self.pending = pending

    def dispatch(self, lease: Lease, index: int) -> bool:
        """Claim a step index once so retries cannot replay an earlier side effect."""
        with self.lock:
            if not lease.active or index in lease.dispatched:
                return False
            lease.dispatched.add(index)
            return True

    def record(
        self,
        lease: Lease,
        owner: str | None,
        record: dict[str, object],
        *,
        topic: TopicNote | None = None,
    ) -> None:
        """Retain a compact, owner-scoped result for later reference resolution."""
        with self.lock:
            if lease.active:
                if topic and self.limit and (note := self.summary.add(topic, owner)):
                    record = {
                        **record,
                        "topic": {"subject": note.subject, "detail": note.detail},
                    }
                    telemetry.record_session_summary(
                        lease.session, self.summary.text(None), self.summary.snapshot()
                    )
                self.records.append((owner, record))
