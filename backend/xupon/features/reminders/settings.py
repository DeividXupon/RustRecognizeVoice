"""Expose notification settings to the terminal and apply explicit setup actions."""

from __future__ import annotations

import asyncio
import queue
import threading
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from xupon.voice_interaction.events import EventPublisher
from xupon.bootstrap.protocol import NtfySettings as SettingsCommand
from xupon.bootstrap.regional import message as localized, regional
from xupon.features.people.profiles import PeopleError, PeopleStore
from xupon.features.reminders.onboarding import SERVER, NtfyOnboarding


def snapshot(store: PeopleStore, selected: str = '') -> dict[str, object]:
    """Build a terminal view of the selected profile's subscription, test deadline and confirmation availability."""
    people = []
    for profile in store.profiles():
        if profile['id'] != selected:
            continue
        state = profile['notifications']
        test = store.notification_test(profile['id'])
        due = test.get('scheduled_for')
        scheduled = datetime.fromtimestamp(due, ZoneInfo(regional().timezone)).strftime('%d/%m às %H:%M' if regional().ui_language == "pt-BR" else '%Y-%m-%d %H:%M') if due else ''
        people.append(dict(id=profile['id'], name=profile['name'], topic=state['topic'],
                           status=state.get('status', 'not_configured'), scheduled=scheduled,
                           test_status=test.get('status', ''),
                           can_confirm=state.get('status') != 'confirmed' and test.get('status') == 'scheduled'
                           and bool(test.get('test_id')) and due is not None and store.clock() >= due))
    return dict(server=SERVER, selected=selected, people=people)


class NtfySettings:
    """Translate keyboard settings actions into profile and delivery operations."""
    def __init__(self, store: PeopleStore, notifications: NtfyOnboarding) -> None:
        """Bind the store and the same onboarding service used for voice requests."""
        self.store, self.notifications = store, notifications

    async def execute(self, action: str, person_id: str = '') -> tuple[dict[str, object], str]:
        """Apply a view, test or receipt confirmation and return the refreshed view and message."""
        if action not in ('view', 'test', 'confirm'):
            raise PeopleError(localized("settings.invalid_settings_operation"))
        message = ''
        if action == 'view' and not person_id:
            message = localized("settings.tell_xupon_whose_ntfy_settings_to")
        if action != 'view':
            profile = self.store.get(person_id)
            if profile is None:
                raise PeopleError(localized("settings.select_a_registered_person"))
            if action == 'test':
                message = await self.notifications.start(profile, retry=True)
            else:
                message = self.notifications.confirm(profile, 'Recebi a notificação de teste.', source='keyboard')
        return snapshot(self.store, person_id), message


class NtfySettingsWorker:
    """Serialize terminal settings actions on a background thread."""
    def __init__(self, emit: EventPublisher, create_service: Callable[[], NtfySettings]) -> None:
        """Keep service creation lazy and bound the queue of unprocessed commands."""
        self.emit, self.create_service = emit, create_service
        self.service: NtfySettings | None = None
        self.jobs: queue.Queue[tuple[int, str, str]] = queue.Queue(maxsize=16)
        self.closed = threading.Event()
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None

    def submit(self, command: SettingsCommand) -> None:
        """Validate the request and queue it, reporting backpressure to the requesting panel."""
        request, action, person = command.get('request'), command.get('action'), command.get('person_id', '')
        if type(request) is not int or request <= 0 or action not in ('view', 'test', 'confirm') or not isinstance(person, str):
            return
        with self.lock:
            if self.closed.is_set():
                return
            try:
                self.jobs.put_nowait((request, action, person))
            except queue.Full:
                self.emit('ntfy_view', request=request, phase='error', data=None,
                          message=localized("settings.wait_for_the_current_operation_before"))
                return
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, name='ntfy-settings', daemon=True)
                self.thread.start()

    def _run(self) -> None:
        """Execute requests sequentially and correlate every result with its request ID."""
        while not self.closed.is_set():
            try:
                request, action, person = self.jobs.get(timeout=.2)
            except queue.Empty:
                continue
            try:
                if self.service is None:
                    self.service = self.create_service()
                data, message = asyncio.run(self.service.execute(action, person))
                fields: dict[str, object] = dict(phase='done', data=data, message=message)
            except Exception as error:
                fields = dict(phase='error', data=None,
                              message=str(error) if isinstance(error, PeopleError) else localized("settings.unable_to_update_ntfy_settings"))
            if not self.closed.is_set():
                self.emit('ntfy_view', request=request, **fields)

    def close(self) -> None:
        """Stop accepting work and briefly join the settings thread."""
        self.closed.set()
        if self.thread:
            self.thread.join(timeout=.05)
