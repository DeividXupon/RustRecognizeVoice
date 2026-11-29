"""Keep a bounded list of useful session topics and their reusable details."""

from dataclasses import dataclass, field

from xupon.conversation.routing.contracts import RouteStep, TopicNote
from xupon.storage.session_history import TopicSnapshot

SUMMARY_CHAR_LIMIT = 1350
TOPIC_CHAR_LIMIT = 80
DETAIL_CHAR_LIMIT = 180


def note_for(step: RouteStep) -> TopicNote | None:
    """Use the router's note or retain its first validated public subject as a heading."""
    if step.topic is not None:
        return step.topic
    return TopicNote(step.entities[0], "") if step.entities else None


def visible_to(scope: str | None, owner: str) -> bool:
    """Allow shared notes and notes for the matching speaker or unidentified audience."""
    return scope == "" or scope == (owner or None)


@dataclass(slots=True)
class Topic:
    """Keep a label and notes in update order, each with its visibility owner."""

    name: str
    notes: list[tuple[str | None, str]] = field(default_factory=list)

    def line(self, owner: str | None) -> str:
        """Render one bullet from public details and details belonging to the reader."""
        details = [
            detail
            for scope, detail in self.notes
            if owner is None or visible_to(scope, owner)
        ]
        if not details:
            return ""
        text = "; ".join(filter(None, details))
        return f"- {self.name}: {text}" if text else f"- {self.name}"


class SessionSummary:
    """Merge useful notes under their topics while keeping the newest content within budget."""

    def __init__(self) -> None:
        """Start with an empty topic list ordered by most recent update."""
        self.topics: dict[str, Topic] = {}

    def add(self, note: TopicNote, owner: str | None) -> TopicNote | None:
        """Store an eligible detail once and return its normalized topic and wording."""
        subject = " ".join(note.subject.split())
        detail = " ".join(note.detail.split())
        if not 0 < len(subject) <= TOPIC_CHAR_LIMIT or len(detail) > DETAIL_CHAR_LIMIT:
            return None
        key = subject.casefold()
        topic = self.topics.get(key) or Topic(subject)
        entry = owner, detail
        if any(
            scope == owner and (not detail or value.casefold() == detail.casefold())
            for scope, value in topic.notes
        ):
            return None
        if detail and (owner, "") in topic.notes:
            topic.notes.remove((owner, ""))
        topic.notes.append(entry)
        self.topics.pop(key, None)
        self.topics[key] = topic
        while len(self.text(None)) > SUMMARY_CHAR_LIMIT:
            oldest_key = next(iter(self.topics))
            oldest = self.topics[oldest_key]
            oldest.notes.pop(0)
            if not oldest.notes:
                del self.topics[oldest_key]
        return TopicNote(topic.name, detail)

    def text(self, owner: str | None) -> str:
        """Render eligible topic bullets, starting with the most recently updated topic."""
        lines = (topic.line(owner) for topic in reversed(self.topics.values()))
        return "\n".join(line for line in lines if line)

    def clear(self) -> None:
        """Drop all topics when the conversation ends or resets."""
        self.topics.clear()

    def snapshot(self) -> TopicSnapshot:
        """Export the eligible notes with their scopes for restoring an active session."""
        return tuple(
            (topic.name, owner, detail)
            for topic in self.topics.values()
            for owner, detail in topic.notes
        )

    def restore(self, notes: TopicSnapshot) -> None:
        """Restore persisted notes through the same validation and size limit."""
        for subject, owner, detail in notes:
            self.add(TopicNote(subject, detail), owner)
