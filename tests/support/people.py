"""Household profiles, test publishers and shared voice workflow fixtures."""

from pathlib import Path
import tempfile
import unittest

import httpx

from tests.support.tool_stream import connection, event
from xupon.adapters.holidays.brasilapi.source import BrasilAPI
from xupon.adapters.notifications.ntfy.onboarding import NtfyTestPublisher
from xupon.features.calendar.service import CalendarService, CalendarStore
from xupon.features.people.profiles import PeopleStore, new_topic
from xupon.features.people.registration import Interview, digest
from xupon.features.people.workflow import PeopleWorkflow
from xupon.features.reminders.onboarding import NtfyOnboarding

TEST_SECRET = "chá de camomila"


def recording_publisher(sent: list[httpx.Request]) -> NtfyTestPublisher:
    def publish(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(
            200,
            json={
                "id": "test-message",
                "topic": request.url.path.strip("/"),
                "time": int(request.headers["At"]),
            },
        )

    return NtfyTestPublisher(httpx.MockTransport(publish))


def populate(store):
    salt = "01" * 16
    verifier = dict(salt=salt, digest=digest(TEST_SECRET, salt))
    for key, name, speakers in [
        ("deivid", "Deivid", ["Deivid-Souza"]),
        ("jessica", "Jessica", []),
    ]:
        profile = dict(
            version=2,
            id=key,
            name=name,
            speaker_ids=speakers,
            secret_verifier=verifier,
            notifications=dict(topic=new_topic(key)),
        )
        store.write_profile(profile, f"# {name}\n\n## Contexto\n")
    return store


class PeopleWorkflowFixture(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.clock = [2000.0]
        self.store = populate(
            PeopleStore(Path(self.folder.name) / "people", clock=lambda: self.clock[0])
        )
        self.sent = []
        self.notifications = NtfyOnboarding(
            self.store, recording_publisher(self.sent), lambda: self.clock[0]
        )
        self.people = PeopleWorkflow(self.store, self.notifications)
        self.calendar = CalendarService(
            CalendarStore(Path(self.folder.name) / "calendar.sqlite3"),
            BrasilAPI(httpx.MockTransport(lambda r: httpx.Response(200, json=[]))),
        )
        self.session = "a" * 32
        self.args = {
            "acao": "criar",
            "data": "2030-12-25",
            "titulo": "Almoço",
            "hora": "12:30",
        }

    async def route(self, name, args, question, speaker=None, history=()):
        call = {"functionCall": {"name": name, "args": args}}
        async with connection([event([call])], None) as (api, requests, _):
            api.people, api.calendar = self.people, self.calendar
            output = [
                x
                async for x in api.stream(
                    question, history, conversation_id=self.session, speaker=speaker
                )
            ]
            challenge = next(
                (
                    x
                    for x in output
                    if isinstance(x, dict) and x.get("event") == "secret_required"
                ),
                None,
            )
            if challenge:
                interview = Interview(self.store)
                interview.challenge_for(
                    challenge["profile_id"], challenge["call"], challenge["session"]
                )
                verified = {}
                self.assertIsNone(interview.answer(TEST_SECRET, verified, self.session))
                output = [
                    x
                    async for x in api.stream(
                        "Pedido autorizado.",
                        conversation_id=self.session,
                        speaker=verified,
                    )
                ]
        return output, requests

    def text(self, output):
        return "".join(x for x in output if isinstance(x, str))
