"""Figuras locais em Markdown; identificação declarada nunca cadastra uma voz."""

from contextlib import contextmanager
from difflib import SequenceMatcher
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import time
import unicodedata

DIRECTORY = Path('data/people')
SEEDS = [('deivid', 'Deivid', ['Deivid-Souza']), ('jessica', 'Jessica', [])]


class PeopleError(RuntimeError):
    pass


def normalized(value):
    return ' '.join(''.join(c for c in unicodedata.normalize('NFKD', value.casefold())
                           if not unicodedata.combining(c)).split())


def new_topic(person_id):
    return f'xupon-{person_id}-{secrets.randbelow(1_000_000):06d}'


class PeopleStore:
    def __init__(self, directory=DIRECTORY, clock=time.time):
        self.directory, self.clock = Path(directory), clock
        self.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(self.directory, 0o700)
        with self.lock():
            for person_id, name, speaker_ids in SEEDS:
                path = self.directory / (person_id + '.md')
                if not path.exists():
                    profile = dict(version=2, id=person_id, name=name, speaker_ids=speaker_ids,
                                   notifications=dict(topic=new_topic(person_id)))
                    self.write_profile(profile, f'# {name}\n\n## Contexto\n\n')
            for path in sorted(self.directory.glob('*.md')):
                profile, body = self.read_profile(path)
                if profile['version'] == 1:
                    # O tópico mudou: confirmação/testes antigos não valem para o novo.
                    profile.update(version=2, notifications={'topic':new_topic(profile['id'])})
                    self.write_profile(profile, body)

    @contextmanager
    def lock(self):
        with (self.directory / '.lock').open('a') as file:
            os.chmod(file.name, 0o600)
            fcntl.flock(file, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(file, fcntl.LOCK_UN)

    def atomic_write(self, path, text):
        fd, temporary = tempfile.mkstemp(dir=self.directory, prefix='.pending-')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as file:
                file.write(text)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def write_profile(self, profile, body):
        if profile.get('version') == 2:
            state = profile['notifications']
            if (('status' in state and state['status'] != 'confirmed')
                    or any(key in state for key in ('test_id', 'scheduled_for', 'test_status'))):
                raise PeopleError('O perfil só pode guardar um cadastro de notificações confirmado.')
        path = self.directory / (profile['id'] + '.md')
        self.atomic_write(path, '---\n' + json.dumps(profile, ensure_ascii=False, indent=2)
                          + '\n---\n' + body)

    def read_profile(self, path):
        try:
            if path.is_symlink() or path.stat().st_size > 32768:
                raise ValueError()
            text = path.read_text(encoding='utf-8')
            if not text.startswith('---\n'):
                raise ValueError()
            header, body = text[4:].split('\n---\n', 1)
            profile = json.loads(header)
            if (profile.get('version') not in (1, 2) or profile.get('id') != path.stem
                    or not re.fullmatch(r'[a-z][a-z0-9]{0,39}', profile['id'])
                    or not isinstance(profile.get('name'), str) or not 1 <= len(profile['name']) <= 80
                    or not isinstance(profile.get('speaker_ids'), list)
                    or any(not isinstance(x, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', x)
                           or re.fullmatch(r'speaker_\d+', x) for x in profile['speaker_ids'])
                    or not isinstance(profile.get('notifications'), dict)
                    or not isinstance(profile['notifications'].get('topic'), str)):
                raise ValueError()
            state = profile['notifications']
            if profile['version'] == 1:
                if state['topic'] != 'xupon' + profile['id']:
                    raise ValueError()
            elif (not re.fullmatch(r'xupon-' + re.escape(profile['id']) + r'-[0-9]{6}', state['topic'])
                  or ('status' in state and state['status'] != 'confirmed')
                  or any(key in state for key in ('test_id', 'scheduled_for', 'test_status'))):
                raise ValueError()
            return profile, body
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            raise PeopleError('Confira os perfis em data/people; não consegui ler uma figura cadastrada.') from error

    def profiles(self):
        return [self.read_profile(path)[0] for path in sorted(self.directory.glob('*.md'))]

    def get(self, person_id):
        return next((p for p in self.profiles() if p['id'] == person_id), None)

    def by_name(self, name):
        if not isinstance(name, str):
            return None
        matches = [p for p in self.profiles() if normalized(name) in (normalized(p['name']), p['id'])]
        return matches[0] if len(matches) == 1 else None

    def similar_names(self, name):
        """Sugestões de grafia, nunca identificação automática ou alias permanente."""
        value = normalized(name)
        if len(value) < 3:
            return []
        return [p for p in self.profiles()
                if SequenceMatcher(None, value, normalized(p['name'])).ratio() >= .72]

    def by_speaker(self, speaker):
        if not isinstance(speaker, dict) or speaker.get('phase') != 'known':
            return None
        matches = [p for p in self.profiles() if speaker.get('speaker_id') in p['speaker_ids']]
        return matches[0] if len(matches) == 1 else None

    def context(self, profile):
        if not profile:
            return ''
        _, body = self.read_profile(self.directory / (profile['id'] + '.md'))
        return body.split('## Contexto', 1)[-1].strip() if '## Contexto' in body else ''

    def update_notifications(self, person_id, update):
        with self.lock():
            profile = self.get(person_id)
            if profile is None:
                raise PeopleError('Essa figura não está cadastrada.')
            _, body = self.read_profile(self.directory / (person_id + '.md'))
            update(profile['notifications'])
            self.write_profile(profile, body)
            return profile

    def _tests(self):
        path = self.directory / 'notification-tests.json'
        try:
            tests = json.loads(path.read_text()) if path.exists() else {}
            if not isinstance(tests, dict):
                raise ValueError()
            return tests
        except (OSError, ValueError) as error:
            raise PeopleError('Não consegui consultar o agendamento do teste de notificações.') from error

    def notification_test(self, person_id):
        with self.lock():
            profile = self.get(person_id)
            record = self._tests().get(person_id, {})
            return record if profile and record.get('topic') == profile['notifications']['topic'] else {}

    def update_notification_state(self, person_id, update):
        """O cadastro no Markdown e o agendamento técnico ficam separados."""
        with self.lock():
            profile = self.get(person_id)
            if profile is None:
                raise PeopleError('Essa figura não está cadastrada.')
            _, body = self.read_profile(self.directory / (person_id + '.md'))
            tests = self._tests()
            topic = profile['notifications']['topic']
            record = tests.get(person_id, {})
            if record.get('topic') != topic:
                record = {'topic':topic}
            old_profile, old_record = json.dumps(profile), json.dumps(record)
            update(profile['notifications'], record)
            if json.dumps(record) != old_record:
                tests[person_id] = record
                self.atomic_write(self.directory / 'notification-tests.json', json.dumps(tests, ensure_ascii=False, indent=2)+'\n')
            if json.dumps(profile) != old_profile:
                self.write_profile(profile, body)
            return profile, record

    def session(self, session_id, update=None):
        """Pendências vinculadas ao contexto; não carregam identidade de outra sessão."""
        with self.lock():
            path = self.directory / 'pending.json'
            try:
                sessions = json.loads(path.read_text()) if path.exists() else {}
                if not isinstance(sessions, dict):
                    raise ValueError()
            except (OSError, ValueError) as error:
                raise PeopleError('Não consegui recuperar o pedido pendente do calendário.') from error
            now = self.clock()
            sessions = {k: v for k, v in sessions.items()
                        if isinstance(v, dict) and 0 <= now - v.get('updated_at', 0) < 86400}
            state = dict(sessions.get(session_id, {}))
            if update:
                update(state)
                state['updated_at'] = now
                sessions[session_id] = state
                sessions = dict(sorted(sessions.items(), key=lambda x: x[1]['updated_at'])[-64:])
                self.atomic_write(path, json.dumps(sessions, ensure_ascii=False, indent=2) + '\n')
            return state
