"""Keep a routing window and single-use turn IDs within one active voice session."""

from collections import deque
from dataclasses import dataclass, field
from threading import RLock
from uuid import uuid4

from xupon.conversation.routing.contracts import RouteStep
from xupon.conversation.routing.steps import Prepared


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


class RoutingState:
    """Bound session-local route history and enforce ownership of pending work."""
    def __init__(self, limit: int) -> None:
        """Configure the retained history length and initialize turn ownership."""
        if limit not in (0, 1, 2):
            raise ValueError("Routing context supports zero, one or two records")
        self.limit = limit
        self.lock = RLock()
        self.session = ""
        self.retired: set[str] = set()
        self.lease: Lease | None = None
        self.seen: dict[str, Lease] = {}
        self.records: deque[tuple[str, dict[str, object]]] = deque(maxlen=limit)
        self.pending: Pending | None = None

    def reset(self) -> None:
        """Clear pending clarifications, recorded outcomes and dispatch ownership."""
        with self.lock:
            if self.lease:
                self.lease.active = False
            self.lease = None
            if self.session:
                self.retired.add(self.session)
            self.session = ""
            self.records.clear()
            self.pending = None
            self.seen.clear()

    def begin(self, session: str | None, turn: str | int | None) -> tuple[Lease, bool]:
        """Claim a turn in the requested session and identify repeated work."""
        with self.lock:
            session = session or uuid4().hex
            key = str(turn) if turn is not None else uuid4().hex
            if session in self.retired:
                return Lease(session, key, active=False, completed=True), False
            if self.session != session:
                self.reset()
                self.session = session
            if key in self.seen:
                return self.seen[key], False
            if self.lease:
                self.lease.active = False
            active = Lease(session, key)
            self.seen[key] = active
            self.lease = active
            return active, True

    def rotate(self, lease: Lease) -> str:
        """Rotate session ownership after a conversation reset."""
        with self.lock:
            prior = lease.session
            self.retired.add(prior)
            self.session = lease.session = uuid4().hex
            self.records.clear()
            self.pending = None
            self.seen = {lease.turn: lease}
            if lease.turn.startswith(prior + ":"):
                self.seen[self.session + lease.turn[len(prior):]] = lease
            return self.session

    def context(self, owner: str) -> tuple[dict[str, object], ...]:
        """Return a snapshot restricted to the requested owner."""
        with self.lock:
            records = [record for user, record in self.records if not user or owner == user]
            if self.pending and (not self.pending.owner or self.pending.owner == owner):
                records.append(self.pending.record)
            return tuple(records[-self.limit:]) if self.limit else ()

    def current_pending(self, lease: Lease) -> Pending | None:
        """Read a pending clarification only for a valid lease."""
        with self.lock:
            return self.pending if lease.active else None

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

    def record(self, lease: Lease, owner: str, record: dict[str, object]) -> None:
        """Retain a compact, owner-scoped result for later reference resolution."""
        with self.lock:
            if lease.active:
                self.records.append((owner, record))
