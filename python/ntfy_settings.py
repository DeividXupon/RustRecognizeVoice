"""Configuração visual do ntfy; abrir/atualizar a tela nunca publica mensagens."""

import asyncio
from datetime import datetime
import queue
import threading
from zoneinfo import ZoneInfo

from ntfy_onboarding import NtfyOnboarding, SERVER
from people import PeopleError, PeopleStore


def snapshot(store, selected=''):
    people = []
    for profile in store.profiles():
        if profile['id'] != selected:
            continue
        state = profile['notifications']
        test = store.notification_test(profile['id'])
        due = test.get('scheduled_for')
        scheduled = datetime.fromtimestamp(due, ZoneInfo('America/Sao_Paulo')).strftime('%d/%m às %H:%M') if due else ''
        people.append(dict(id=profile['id'], name=profile['name'], topic=state['topic'],
                           status=state.get('status', 'not_configured'), scheduled=scheduled,
                           test_status=test.get('status', ''),
                           can_confirm=state.get('status') != 'confirmed' and test.get('status') == 'scheduled'
                           and bool(test.get('test_id')) and bool(due) and store.clock() >= due))
    return dict(server=SERVER, selected=selected, people=people)


class NtfySettings:
    def __init__(self, store=None, notifications=None):
        self.store, self.notifications = store, notifications

    async def execute(self, action, person_id=''):
        if action not in ('view', 'test', 'confirm'):
            raise PeopleError('Ação de configuração inválida.')
        if self.store is None:
            self.store = PeopleStore()
        if self.notifications is None:
            self.notifications = NtfyOnboarding(self.store)
        message = ''
        if action == 'view' and not person_id:
            message = 'Diga ao Xupon de quem é a configuração do ntfy. Nenhum tópico é exibido sem identificar a pessoa.'
        if action != 'view':
            profile = self.store.get(person_id)
            if profile is None:
                raise PeopleError('Selecione uma pessoa cadastrada.')
            if action == 'test':
                message = await self.notifications.start(profile, retry=True)
            else:
                message = self.notifications.confirm(profile, 'Recebi a notificação de teste.', source='keyboard')
        return snapshot(self.store, person_id), message


class NtfySettingsWorker:
    def __init__(self, emit, service=None):
        self.emit, self.service = emit, service or NtfySettings()
        self.jobs = queue.Queue(maxsize=16)
        self.closed = threading.Event()
        self.lock = threading.Lock()
        self.thread = None

    def submit(self, command):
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
                          message='Aguarde a operação atual antes de tentar novamente.')
                return
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, name='ntfy-settings', daemon=True)
                self.thread.start()

    def _run(self):
        while not self.closed.is_set():
            try:
                request, action, person = self.jobs.get(timeout=.2)
            except queue.Empty:
                continue
            try:
                data, message = asyncio.run(self.service.execute(action, person))
                fields = dict(phase='done', data=data, message=message)
            except Exception as error:
                fields = dict(phase='error', data=None,
                              message=str(error) if isinstance(error, PeopleError) else 'Não consegui atualizar a configuração do ntfy.')
            if not self.closed.is_set():
                self.emit('ntfy_view', request=request, **fields)

    def close(self):
        self.closed.set()
        if self.thread:
            self.thread.join(timeout=.05)
