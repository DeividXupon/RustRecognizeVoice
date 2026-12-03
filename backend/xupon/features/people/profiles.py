"""Store local identities and preferences in Markdown profiles."""

from __future__ import annotations

import json
import os
import re
import secrets
import sys
import tempfile
import time
import unicodedata
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from difflib import SequenceMatcher
from pathlib import Path
from typing import cast

from filelock import FileLock

from xupon.bootstrap.regional import message as localized
from xupon.features.people.identification import LOCAL_SPEAKER_PREFIX
from xupon.features.people.records import (
    NotificationState,
    Profile,
    SessionState,
    TestState,
    is_live_session,
    is_test_state,
)

DIRECTORY = Path("data/people")


class PeopleError(RuntimeError):
    """A household profile error that can be reported to the user."""

    pass


def normalized(value: str) -> str:
    """Produce an accent- and case-insensitive comparison key and collapse repeated spaces."""
    return " ".join(
        "".join(
            c
            for c in unicodedata.normalize("NFKD", value.casefold())
            if not unicodedata.combining(c)
        ).split()
    )


def new_topic(person_id: str) -> str:
    """Generate a per-person notification topic with a random six-digit suffix."""
    return f"xupon-{person_id}-{secrets.randbelow(1_000_000):06d}"


def profile_context(body: str) -> str:
    """Read the first public preference section from a stored profile body."""
    heading = re.search(r"^## (?:Context|Contexto)[ \t]*$", body, re.MULTILINE)
    return (
        re.split(
            r"^#{1,2}[ \t]+", body[heading.end() :], maxsplit=1, flags=re.MULTILINE
        )[0].strip()
        if heading
        else ""
    )


class PeopleStore:
    """Persist private Markdown profiles and serialize updates across worker processes."""

    def __init__(
        self, directory: str | Path = DIRECTORY, clock: Callable[[], float] = time.time
    ) -> None:
        """Create the private directory and migrate legacy notification topics under the store lock."""
        self.directory, self.clock = Path(directory), clock
        self.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(self.directory, 0o700)
        with self.lock():
            for path in sorted(self.directory.glob("*.md")):
                profile, body = self.read_profile(path)
                if profile["version"] == 1:
                    # Changing the topic invalidates confirmations and tests for the previous
                    # destination.
                    profile.update(
                        {
                            "version": 2,
                            "notifications": {"topic": new_topic(profile["id"])},
                        }
                    )
                    self.write_profile(profile, body)

    @contextmanager
    def lock(self) -> Iterator[None]:
        """Hold an exclusive file lock across read-modify-write operations."""
        path = self.directory / ".lock"
        if sys.platform == "win32":
            with FileLock(path, mode=0o600):
                yield
            return

        import fcntl

        with path.open("a") as file:
            os.chmod(file.name, 0o600)
            fcntl.flock(file, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(file, fcntl.LOCK_UN)

    def atomic_write(self, path: Path, text: str) -> None:
        """Flush a temporary file in the same directory before replacing the destination atomically."""
        fd, temporary = tempfile.mkstemp(dir=self.directory, prefix=".pending-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                file.write(text)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def write_profile(self, profile: Profile, body: str) -> None:
        """Persist validated front matter and retain the caller's Markdown body."""
        if profile.get("version") == 2:
            state = profile["notifications"]
            if ("status" in state and state["status"] != "confirmed") or any(
                key in state for key in ("test_id", "scheduled_for", "test_status")
            ):
                raise PeopleError(
                    localized(
                        "profiles.only_confirmed_notification_settings_can_be",
                        spoken=True,
                    )
                )
        path = self.directory / (profile["id"] + ".md")
        self.atomic_write(
            path,
            "---\n"
            + json.dumps(profile, ensure_ascii=False, indent=2)
            + "\n---\n"
            + body,
        )

    def read_profile(self, path: Path) -> tuple[Profile, str]:
        """Load the profile contract from a legacy Markdown document."""
        return self.read_legacy_profile(path)

    @staticmethod
    def read_legacy_profile(path: Path) -> tuple[Profile, str]:
        """Validate size, identity, ownership of the notification topic and supported version before returning header and body."""
        try:
            if path.is_symlink() or path.stat().st_size > 32768:
                raise ValueError()
            text = path.read_text(encoding="utf-8")
            if not text.startswith("---\n"):
                raise ValueError()
            header, body = text[4:].split("\n---\n", 1)
            profile = json.loads(header)
            if (
                profile.get("version") not in (1, 2)
                or profile.get("id") != path.stem
                or not re.fullmatch(r"[a-z][a-z0-9]{0,39}", profile["id"])
                or not isinstance(profile.get("name"), str)
                or not 1 <= len(profile["name"]) <= 80
                or not isinstance(profile.get("speaker_ids"), list)
                or any(
                    not isinstance(x, str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", x)
                    or re.fullmatch(r"speaker_\d+", x)
                    for x in profile["speaker_ids"]
                )
                or not isinstance(profile.get("notifications"), dict)
                or not isinstance(profile["notifications"].get("topic"), str)
            ):
                raise ValueError()
            state = profile["notifications"]
            verifier = profile.get("secret_verifier")
            readings = profile.get("readings", [])
            if (
                (
                    verifier is not None
                    and (
                        not isinstance(verifier, dict)
                        or not all(isinstance(v, str) for v in verifier.values())
                    )
                )
                or not isinstance(readings, list)
                or any(
                    not isinstance(row, dict)
                    or not all(isinstance(v, str) for v in row.values())
                    for row in readings
                )
                or any(
                    key in state and not isinstance(state[key], str)
                    for key in ("status", "confirmation_source")
                )
                or ("confirmed_at" in state and type(state["confirmed_at"]) is not int)
            ):
                raise ValueError()
            if profile["version"] == 1:
                if state["topic"] != "xupon" + profile["id"]:
                    raise ValueError()
            elif (
                not re.fullmatch(
                    r"xupon-" + re.escape(profile["id"]) + r"-[0-9]{6}", state["topic"]
                )
                or ("status" in state and state["status"] != "confirmed")
                or any(
                    key in state for key in ("test_id", "scheduled_for", "test_status")
                )
            ):
                raise ValueError()
            return cast(Profile, profile), body
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            raise PeopleError(
                localized("profiles.unable_to_read_a_registered_profile", spoken=True)
            ) from error

    def profiles(self) -> list[Profile]:
        """Load all valid profiles in stable filename order. Surface corrupt records as PeopleError."""
        return [
            self.read_profile(path)[0] for path in sorted(self.directory.glob("*.md"))
        ]

    def get(self, person_id: str) -> Profile | None:
        """Return the profile with the exact stable ID, or None when absent."""
        return next((p for p in self.profiles() if p["id"] == person_id), None)

    def by_name(self, name: object) -> Profile | None:
        """Match an exact normalized display name or ID only when the match is unique."""
        if not isinstance(name, str):
            return None
        matches = [
            p
            for p in self.profiles()
            if normalized(name) in (normalized(p["name"]), p["id"])
        ]
        return matches[0] if len(matches) == 1 else None

    def similar_names(self, name: str) -> list[Profile]:
        """Suggest similar spellings for explicit confirmation. A suggestion never grants access."""
        value = normalized(name)
        if len(value) < 3:
            return []
        return [
            p
            for p in self.profiles()
            if SequenceMatcher(None, value, normalized(p["name"])).ratio() >= 0.72
        ]

    def by_speaker(self, speaker: object) -> Profile | None:
        """Resolve a known voice only when its enrolled speaker ID belongs to exactly one profile."""
        if not isinstance(speaker, dict) or speaker.get("phase") != "known":
            return None
        speaker_id = speaker.get("speaker_id")
        if not isinstance(speaker_id, str):
            return None
        if speaker_id.startswith(LOCAL_SPEAKER_PREFIX):
            profile = self.get(speaker_id.removeprefix(LOCAL_SPEAKER_PREFIX))
            return profile if profile and profile.get("readings") else None
        matches = [p for p in self.profiles() if speaker_id in p["speaker_ids"]]
        return matches[0] if len(matches) == 1 else None

    def speaker_recordings(self) -> dict[str, tuple[Path, ...]]:
        """Expose only the approved local WAV paths and their stable profile IDs."""
        directory = self.directory.resolve()
        recordings: dict[str, tuple[Path, ...]] = {}
        for profile in self.profiles():
            paths: dict[Path, None] = {}
            for reading in profile.get("readings", []):
                relative = Path(reading.get("path", ""))
                if relative.is_absolute() or ".." in relative.parts:
                    continue
                try:
                    path = (directory / relative).resolve(strict=True)
                    if path.is_relative_to(directory) and path.is_file():
                        paths[path] = None
                except (OSError, ValueError, RuntimeError):
                    continue
            if paths:
                recordings[profile["id"]] = tuple(paths)
        return recordings

    def context(self, profile: Mapping[str, object] | None) -> str:
        """Read the first Context section from the current profile for personalization."""
        person_id = profile.get("id") if profile else None
        if not isinstance(person_id, str):
            return ""
        body: str
        _, body = self.read_profile(self.directory / (person_id + ".md"))
        return profile_context(body)

    def update_notifications(
        self, person_id: str, update: Callable[[NotificationState], None]
    ) -> Profile:
        """Apply a notification edit while holding the profile lock and preserve its Markdown body."""
        with self.lock():
            profile = self.get(person_id)
            if profile is None:
                raise PeopleError(
                    localized("profiles.this_person_is_not_registered", spoken=True)
                )
            _, body = self.read_profile(self.directory / (person_id + ".md"))
            update(profile["notifications"])
            self.write_profile(profile, body)
            return profile

    def _tests(self) -> dict[str, TestState]:
        """Read the technical delivery-test records kept outside the human-readable profile."""
        path = self.directory / "notification-tests.json"
        try:
            tests = json.loads(path.read_text()) if path.exists() else {}
            if not isinstance(tests, dict):
                raise ValueError()
            checked: dict[str, TestState] = {}
            for person_id, record in tests.items():
                if not is_test_state(record):
                    raise ValueError()
                checked[person_id] = record
            return checked
        except (OSError, ValueError) as error:
            raise PeopleError(
                localized("profiles.unable_to_check_the_scheduled_test", spoken=True)
            ) from error

    def notification_test(self, person_id: str) -> TestState:
        """Return test state only when its topic still matches the profile's current topic."""
        with self.lock():
            profile = self.get(person_id)
            record = self._tests().get(person_id, {})
            return (
                record
                if profile and record.get("topic") == profile["notifications"]["topic"]
                else {}
            )

    def update_notification_state(
        self,
        person_id: str,
        update: Callable[[NotificationState, TestState], None],
    ) -> tuple[Profile, TestState]:
        """Serialize profile and delivery-test edits, writing only changed records."""
        with self.lock():
            profile = self.get(person_id)
            if profile is None:
                raise PeopleError(
                    localized("profiles.this_person_is_not_registered", spoken=True)
                )
            _, body = self.read_profile(self.directory / (person_id + ".md"))
            tests = self._tests()
            topic = profile["notifications"]["topic"]
            record: TestState = tests.get(person_id, {})
            if record.get("topic") != topic:
                record = {"topic": topic}
            old_profile, old_record = json.dumps(profile), json.dumps(record)
            update(profile["notifications"], record)
            if json.dumps(record) != old_record:
                tests[person_id] = record
                self.atomic_write(
                    self.directory / "notification-tests.json",
                    json.dumps(tests, ensure_ascii=False, indent=2) + "\n",
                )
            if json.dumps(profile) != old_profile:
                self.write_profile(profile, body)
            return profile, record

    def session(
        self, session_id: str, update: Callable[[SessionState], object] | None = None
    ) -> SessionState:
        """Read or update session-local pending requests. Expire day-old entries and keep the latest 64."""
        with self.lock():
            path = self.directory / "pending.json"
            try:
                sessions = json.loads(path.read_text()) if path.exists() else {}
                if not isinstance(sessions, dict):
                    raise ValueError()
            except (OSError, ValueError) as error:
                raise PeopleError(
                    localized(
                        "profiles.unable_to_recover_the_pending_calendar", spoken=True
                    )
                ) from error
            now = self.clock()
            live: dict[str, SessionState] = {
                k: v for k, v in sessions.items() if is_live_session(v, now)
            }
            state: SessionState = live.get(session_id, {}).copy()
            if update:
                update(state)
                state["updated_at"] = now
                live[session_id] = state
                live = dict(
                    sorted(live.items(), key=lambda item: item[1]["updated_at"])[-64:]
                )
                self.atomic_write(
                    path, json.dumps(live, ensure_ascii=False, indent=2) + "\n"
                )
            return state
