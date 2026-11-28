"""Collect a name and approved voice sample through a guided registration conversation."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import queue
import re
import secrets
import shutil
import tempfile
import threading
import wave
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import ParamSpec

from xupon.bootstrap.regional import message, regional
from xupon.conversation.ports import JSONValue, StructuredReply
from xupon.features.people.profiles import PeopleError, PeopleStore, new_topic, normalized
from xupon.features.people.records import Profile
from xupon.features.reminders.onboarding import LETTERS
from xupon.voice_interaction.events import EventPublisher, TurnFields

READINGS = tuple(message(f"people.reading{i}", spoken=True) for i in range(1, 4))
NAME = message("people.name", spoken=True)
REVIEW = message("people.review", spoken=True)
REVIEW_HELP = message("people.review_help", spoken=True)
PREFERENCES = message("people.preferences", spoken=True)
SECRET = message("people.secret", spoken=True)
YES = {'yes', 'correct', 'that is right', 'yes correct', 'sim', 'confirmo', 'correto', 'esta correto', 'isso', 'isso mesmo', 'esta certo',
       'sim esta correto', 'sim esta certo', 'sim confirmo', 'esta certinho'}
USE_TAKE = YES | {'use it', 'keep it', 'save it', 'that sounds good', 'use this recording', 'pode usar', 'usar', 'use esse audio', 'usar esse audio', 'pode usar esse audio',
                  'sim pode usar', 'quero usar esse audio', 'pode salvar', 'ficou bom',
                  'ficou bom pode usar', 'pode usar esse mesmo', 'guarda esse', 'pode guardar',
                  'pode seguir', 'pode passar pro proximo', 'ta bom assim', 'pode ser esse',
                  'usa esse audio', 'usa esse mesmo', 'nao precisa gravar de novo',
                  'pode', 'pode usar o audio', 'usar o audio', 'quero usar o audio'}
RETRY = re.compile(r'(?:nao(?: quero usar)?|(?:prefiro |quero |vamos )?'
                   r'(?:(?:tentar|gravar) (?:de novo|outra vez|novamente)|repetir|refazer|regravar|de novo))')
START = re.compile(
    r'(?:por favor )?(?:eu )?(?:quero |gostaria de |preciso |pode |poderia |vamos )?'
    r'(?:me cadastr(?:ar|a|e)|me registr(?:ar|a|e)|cadastre me|registre me|cadastro(?: de pessoa)?|'
    r'(?:cadastr[ae]r?|registr[ae]r?) (?:uma nova pessoa|uma pessoa|nova pessoa|alguem|meu perfil)|'
    r'(?:abrir|abra|iniciar|inicie|fazer|faca) (?:o |um |meu )?cadastro(?: de pessoa)?)'
    r'(?: por favor)?'
)


def words(text: str) -> str:
    """Normalize punctuation, accents and whitespace for spoken passphrase comparison."""
    return ' '.join(re.findall(r'[^\W_]+', normalized(text)))


def digest(secret: str, salt: str) -> str:
    """Derive a hexadecimal scrypt verifier from normalized words and a per-profile salt."""
    return hashlib.scrypt(words(secret).encode(), salt=bytes.fromhex(salt),
                          n=16384, r=8, p=1).hex()


def save_registration(store: PeopleStore, name: str, preferences: str, samples: Sequence[bytes], secret: str) -> None:
    """Commit the new profile and private WAV readings under the store lock. Clean up recordings on failure."""
    # Give new profiles their own ID so a reused name cannot inherit a deleted profile's events.
    stem = re.sub('[^a-z0-9]', '', normalized(name))[:24] or 'p'
    person_id = stem + secrets.token_hex(8)
    salt = secrets.token_hex(16)
    verifier = dict(salt=salt, digest=digest(secret, salt))
    with store.lock():
        if store.get(person_id) or store.by_name(name):
            raise PeopleError(message("people.duplicate", spoken=True))
        directory = Path(tempfile.mkdtemp(prefix=person_id + '-', dir=store.directory))
        try:
            readings = []
            for index, pcm in enumerate(samples, 1):
                path = directory / f'leitura-{index}.wav'
                with path.open('xb') as file:
                    os.fchmod(file.fileno(), 0o600)
                    with wave.open(file, 'wb') as audio:
                        audio.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                        audio.writeframes(pcm)
                readings.append(dict(text=READINGS[index - 1], path=str(path.relative_to(directory.parent))))
            profile: Profile = dict(version=2, id=person_id, name=name, speaker_ids=[],
                           notifications=dict(topic=new_topic(person_id)), readings=readings,
                           secret_verifier=verifier)
            heading = 'Contexto' if regional().speech_code == 'pt' else 'Context'
            store.write_profile(profile, f'# {name}\n\n## {heading}\n\n{preferences}\n')
        except BaseException:
            shutil.rmtree(directory)
            raise


REPEAT_NAME = message("people.repeat_name", spoken=True)
NAME_UNAVAILABLE = message("people.name_unavailable", spoken=True)
READ_INTRO = message("people.read_intro", spoken=True)
READ_AGAIN = message("people.read_again", spoken=True)


def reading_prompt(index: int) -> str:
    """Format the localized prompt for the zero-based enrollment reading index."""
    return message("people.read_turn", spoken=True, index=index + 1, text=READINGS[index])


FIXED_PROMPTS = frozenset({
    NAME, REVIEW, REVIEW_HELP, PREFERENCES, SECRET, REPEAT_NAME, NAME_UNAVAILABLE,
    READ_INTRO + reading_prompt(0), message("people.cancelled", spoken=True), message("people.blocked", spoken=True),
    *(reading_prompt(i) for i in range(len(READINGS))),
    *(READ_AGAIN + reading_prompt(i) for i in range(len(READINGS))),
})


def interpret_name(
    text: str, previous: str, confirming: bool, project: str | None, *, generate: StructuredReply,
) -> dict[str, object]:
    """Request a structured interpretation of a spoken name or correction and its confirmation state."""
    schema: dict[str, JSONValue] = {'type': 'OBJECT', 'properties': {
        'acao': {'type': 'STRING', 'enum': ['nome', 'confirmar', 'repetir']},
        'nome': {'type': 'STRING'}}, 'required': ['acao', 'nome']}
    instruction = (
        'Interprete a fala de quem está cadastrando seu próprio nome. Retorne apenas os dados. '
        'Com acao nome, extraia nome e sobrenome ou aplique a correção ao nome anterior. '
        'Preserve a grafia, acentos e sobrenomes informados. Remova introduções e hesitações. '
        'Por exemplo, “o meu nome é Alex Souza” resulta em “Alex Souza”. '
        'Se já foi soletrado “Alex Sousa” e a pessoa diz “o sobrenome é com z”, '
        'o novo nome é “Alex Souza”. Uma correção sempre exige nova soletração. '
        'Use confirmar somente em resposta afirmativa inequívoca à soletração, sem correção. '
        'Se a pessoa negar sem corrigir, faltar sobrenome ou houver dúvida, use repetir. '
        'Para confirmar ou repetir, deixe nome vazio. Nunca invente nomes nem escreva perguntas.'
    )
    return generate(project, instruction, dict(
        fala=text, nome_anterior=previous, aguardando_confirmacao=confirming), schema)


def interpret_review(text: str, project: str | None, *, generate: StructuredReply) -> dict[str, object]:
    """Ask the structured writer whether the user accepts or wants to repeat the current recording."""
    schema: dict[str, JSONValue] = {'type': 'OBJECT', 'properties': {'acao': {
        'type': 'STRING', 'enum': ['usar', 'regravar', 'esclarecer']}}, 'required': ['acao']}
    instruction = (
        'A pessoa acabou de ler um texto e responde se quer usar a gravação atual ou tentar de novo. '
        'Interprete a decisão expressa na fala inteira, incluindo negações e autocorreções. '
        'Aprovar a tomada ou pedir para seguir para a próxima leitura significa usar. '
        'Rejeitar a tomada ou pedir outra tentativa significa regravar. '
        '“Não, ficou boa assim” aprova. “Sim, mas quero gravar outra vez” pede regravação. '
        'Se houver dúvida, alternativas sem escolha, pergunta ou assunto diferente, use esclarecer.'
    )
    return generate(project, instruction, {'fala': text}, schema)


NameParser = Callable[[str, str, bool, str | None], dict[str, object]]
ReviewParser = Callable[[str, str | None], dict[str, object]]
P = ParamSpec("P")


class Interview:
    """Own enrollment and secret verification across successive voice turns."""
    def __init__(
        self, store: PeopleStore | None = None, project: str | None = None,
        name_parser: NameParser | None = None, review_parser: ReviewParser | None = None,
        structured: StructuredReply | None = None,
    ) -> None:
        """Bind parser callbacks or the configured structured writer and start outside an interview."""
        self.project = project
        self.name_parser = name_parser or (partial(interpret_name, generate=structured) if structured else None)
        self.review_parser = review_parser or (partial(interpret_review, generate=structured) if structured else None)
        self.store = store
        self.private_turn: int | None = None
        self.reset()

    def reset(self) -> None:
        """Discard captured samples, verification challenges and pending parser results."""
        self.step = self.name = self.preferences = ''
        self.samples: list[bytes] = []
        self.take = b''
        self.challenge: tuple[str, dict[str, object], str] | None = None
        self.pending_result: queue.SimpleQueue[dict[str, object] | None] | None = None

    def challenge_for(self, profile_id: str, call: dict[str, object], session: str) -> None:
        """Bind a protected call to its original profile and session before requesting the secret."""
        self.reset()
        self.challenge = (profile_id, call, session)
        self.step = 'verify'

    def capture(self, turn_id: int, pcm: bytes, identify: Callable[[int, bytes], None] | None) -> None:
        """Keep reading audio locally during enrollment and delegate ordinary requests to identification."""
        if self.step == 'read':
            self.take = pcm
        elif not self.step and identify:
            identify(turn_id, pcm)

    def reading(self) -> str:
        """Advance to the next recording prompt based on the number of accepted samples."""
        self.step = 'read'
        return reading_prompt(len(self.samples))

    def start(self) -> str:
        """Begin a new enrollment by requesting the person's name."""
        self.step = 'name'
        return NAME

    def transcription(
        self, fields: TurnFields, speaker: dict[str, object], session: str, emit: EventPublisher, *,
        routed: bool = False,
    ) -> str | None:
        """Consume local interview turns and redact private speech before events reach the terminal."""
        if fields['id'] == self.private_turn:
            fields['text'] = ''
            return None
        if routed and not self.step:
            return None
        text = fields.get('text', '').strip()
        if self.step:
            fields['text'] = ''
        else:
            text = re.sub(r'^xupon\b[\s,:;.!?]*', '', text, flags=re.I).strip()
        if fields.get('phase') != 'done' or not text and not (self.step == 'read' and self.take):
            return None
        was_active = bool(self.step)
        reply = self.answer(text, speaker, session)
        if was_active or reply is not None:
            self.private_turn = fields['id']
            fields['text'] = message("people.authorized") if 'authorized_call' in speaker else message("people.received")
            emit('registration', id=fields['id'], prompt=(reply or message("people.interpreting")) if self.step else '')
        return reply

    def answer(self, text: str, speaker: dict[str, object], session: str) -> str | None:
        """Advance the current interview. Return None when the original request should resume routing."""
        value = words(text)
        if not self.step:
            if not START.fullmatch(value) and value not in ('register me', 'register a person', 'create my profile', 'i want to register', 'start registration'):
                return None
            return self.start()
        if value in ('cancelar', 'cancelar cadastro', 'cancelar pedido', 'cancel', 'cancel registration', 'cancel request'):
            self.reset()
            return message("people.cancelled", spoken=True)
        if self.step == 'verify':
            assert self.challenge is not None
            profile_id, call, expected = self.challenge
            self.reset()
            if self.store is None:
                self.store = PeopleStore()
            try:
                profile = self.store.get(profile_id)
                recognized = self.store.by_speaker(speaker)
                verifier = profile and profile.get('secret_verifier')
                matches = (expected and expected == session and value and verifier
                           and (not recognized or recognized['id'] == profile_id)) and hmac.compare_digest(
                    digest(text, verifier['salt']), verifier['digest'])
            except (PeopleError, OSError, ValueError, KeyError, TypeError):
                matches = False
            if not matches:
                return message("people.blocked", spoken=True)
            speaker['authorized_call'] = (profile_id, call)
            speaker['authorized_session'] = expected
            return None
        if self.step == 'confirm' and value in YES:
            return READ_INTRO + self.reading()
        if self.step in ('name', 'confirm'):
            if self.name_parser is None:
                return NAME_UNAVAILABLE
            return self.start_interpretation(self.name_parser, text, self.name, self.step == 'confirm', self.project)
        if self.step == 'read':
            if not self.take:
                return READ_AGAIN + self.reading()
            self.step = 'review'
            return REVIEW
        if self.step == 'review':
            if value in USE_TAKE:
                return self.review_decision('usar')
            if RETRY.fullmatch(value) or value in ('record again', 'try again', 'redo it', 'no'):
                return self.review_decision('regravar')
            if self.review_parser is None:
                return REVIEW_HELP
            return self.start_interpretation(self.review_parser, text, self.project)
        if self.step == 'preferences':
            if not value or len(text) > 2000:
                return PREFERENCES
            self.preferences = text
            self.step = 'secret'
            return SECRET
        if not value or len(text) > 256:
            return SECRET
        try:
            if self.store is None:
                self.store = PeopleStore()
            save_registration(self.store, self.name, self.preferences, self.samples, text)
            return message("people.finished", spoken=True, name=self.name)
        except PeopleError as error:
            return str(error)
        except OSError:
            return message("people.save_failed", spoken=True)
        finally:
            self.reset()

    def start_interpretation(self, parser: Callable[P, dict[str, object]], *args: P.args, **kwargs: P.kwargs) -> str:
        """Run one parser off the capture thread and queue its structured result for polling."""
        result = self.pending_result = queue.SimpleQueue()
        def parse() -> None:
            """Convert a parser failure into the same recoverable state as a missing interpretation."""
            try:
                parsed = parser(*args, **kwargs)
            except Exception:
                parsed = None
            result.put(parsed)
        threading.Thread(target=parse, name='registration-interpretation', daemon=True).start()
        return ''

    def review_decision(self, action: object) -> str:
        """Accept the recording, request another take, or repeat the review instructions."""
        if action == 'usar':
            self.samples.append(self.take)
        elif action != 'regravar':
            return REVIEW_HELP
        self.take = b''
        if len(self.samples) < len(READINGS):
            return self.reading()
        self.step = 'preferences'
        return PREFERENCES

    def poll_interpretation(self) -> str | None:
        """Consume a completed parser result without blocking and return the next local prompt."""
        if self.pending_result is None:
            return None
        try:
            parsed = self.pending_result.get_nowait()
        except queue.Empty:
            return None
        self.pending_result = None
        if self.step == 'review':
            return self.review_decision(parsed.get('acao') if isinstance(parsed, dict) else None)
        if parsed is None:
            return NAME_UNAVAILABLE
        if isinstance(parsed, dict):
            action, name = parsed.get('acao'), parsed.get('nome')
            if action == 'confirmar' and self.step == 'confirm' and name == '':
                return READ_INTRO + self.reading()
            if (action == 'nome' and isinstance(name, str) and len(name) <= 80 and ' ' in name
                    and re.fullmatch(r"[^\W\d_]+(?:[’' -][^\W\d_]+)+", name)
                    and not re.match(r'^(?:(?:o )?meu nome (?:e|eh)|eu sou|me chamo)\b', words(name))):
                self.name = name
                self.step = 'confirm'
                space = ', space, ' if regional().speech_code == 'en' else ', espaço, '
                spelled = space.join(
                    ', '.join(LETTERS.get(char, char) for char in part.lower()) for part in name.split())
                return message("people.name_check", spoken=True, name=name, spelled=spelled)
        self.step = 'name'
        return REPEAT_NAME
