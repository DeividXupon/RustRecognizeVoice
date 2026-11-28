"""Resolve calendar authorship and notification setup within the active conversation."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Sequence
from uuid import uuid4

from xupon.bootstrap.regional import message as localized, regional
from xupon.conversation.ports import HistoryItem
from xupon.conversation.tools import Author, ToolCall
from xupon.features.people.profiles import PeopleError, PeopleStore, normalized
from xupon.features.people.records import AuthorizedCall, Profile, SessionState, is_authorized_call
from xupon.features.people.spoken_name import spoken_identity as spoken_identity
from xupon.features.reminders.onboarding import NtfyOnboarding

AUTHOR_FUNCTION = 'informar_autor_calendario'
NOTIFICATION_FUNCTION = 'notificacoes_da_figura'
AUTHOR_DECLARATION: dict[str, object] = {
    'name': AUTHOR_FUNCTION,
    'description': localized("workflow.identify_the_requester_of_a_pending", spoken=True),
    'parameters': {'type': 'OBJECT', 'properties': {
        'nome': {'type': 'STRING', 'description': localized("workflow.name_exactly_as_transcribed_only_use", spoken=True)}},
        'required': ['nome']},
}
NOTIFICATION_DECLARATION: dict[str, object] = {
    'name': NOTIFICATION_FUNCTION,
    'description': (localized("workflow.handle_explicit_ntfy_requests_to_open", spoken=True)),
    'parameters': {'type': 'OBJECT', 'properties': {
        'acao': {'type': 'STRING', 'enum': ['mostrar_configuracao', 'confirmar_recebimento', 'reenviar_teste']},
        'nome': {'type': 'STRING', 'description': localized("workflow.name_given_in_this_turn_optional", spoken=True)}},
        'required': ['acao']},
}


class SecretRequired(Exception):
    """Suspend a protected operation until its owner completes the session-bound challenge."""
    def __init__(self, profile: Author, call: dict[str, object], question: str, previous: str, session_id: str) -> None:
        """Capture the original call and conversational wording needed to resume after verification."""
        self.profile = profile
        self.session_id = session_id
        self.call = dict(call, question=question, previous=previous)


class PeopleWorkflow:
    """Create per-turn identity context from the speaker, session and recent reply."""
    def __init__(self, store: PeopleStore, notifications: NtfyOnboarding) -> None:
        """Bind the profile store and notification service and allocate a default session."""
        self.store, self.notifications = store, notifications
        self.session_id = uuid4().hex

    async def turn(self, session_id: str | None, speaker: dict[str, object] | None,
                   question: str, history: Sequence[HistoryItem]) -> "PeopleTurn":
        """Wait briefly for in-flight identification and reconcile pending prompts with the last visible reply."""
        # Identification runs alongside transcription. Wait only for work already in flight for
        # this turn.
        deadline = time.monotonic() + 1.5
        while isinstance(speaker, dict) and speaker.get('phase') == 'identifying' and time.monotonic() < deadline:
            await asyncio.sleep(.03)
        actor = self.store.by_speaker(speaker)
        previous = next((x['text'] for x in reversed(history) if x.get('role') == 'model'), '')
        turn = PeopleTurn(self, session_id or self.session_id, actor, question, previous, speaker)
        state = turn.state()
        # A reply to several requests ends with a separate paragraph for its outstanding question.
        final_paragraph = previous.rsplit('\n\n', 1)[-1].strip()
        for key in ('calendar_prompt', 'notification_prompt'):
            if state.get(key) and normalized(final_paragraph) == normalized(state[key]):
                turn.previous = previous = final_paragraph
                break
        if (state.get('notification_prompt')
                and normalized(previous) != normalized(state['notification_prompt'])):
            turn.clear_notification_identity()
        if (state.get('calendar_request', {}).get('acao') in ('remover', 'remover_todos')
                and state.get('calendar_prompt')
                and normalized(previous) != normalized(state['calendar_prompt'])):
            # A name supplied after a change of subject must not resume an old deletion.
            turn.calendar_committed()
        return turn


class PeopleTurn:
    """Resolve authorship, protected operations and notification settings for one user turn."""
    def __init__(
        self, workflow: PeopleWorkflow, session_id: str, actor: Profile | None, question: str,
        previous: str, speaker: dict[str, object] | None = None,
    ) -> None:
        """Bind the current speaker and consume a verified call only in its original session."""
        self.workflow, self.store = workflow, workflow.store
        self.session_id, self.actor = session_id, actor
        self.question, self.previous = question, previous
        self.speaker = speaker
        self.settings_person = ''
        self.authorized_call: AuthorizedCall | None = None
        self.verified_profile: Profile | None = None
        if isinstance(speaker, dict) and 'authorized_call' in speaker:
            pending = speaker.pop('authorized_call')
            if not (isinstance(pending, tuple) and len(pending) == 2
                    and isinstance(pending[0], str) and is_authorized_call(pending[1])):
                raise PeopleError(localized("people.blocked", spoken=True))
            profile_id, self.authorized_call = pending
            if speaker.pop('authorized_session', None) != self.session_id or (actor and actor['id'] != profile_id):
                raise PeopleError(localized("people.blocked", spoken=True))
            self.verified_profile = self.store.get(profile_id)
            if not self.verified_profile:
                raise PeopleError(localized("workflow.the_profile_for_this_request_no", spoken=True))
            self.actor = self.verified_profile
            self.question = self.authorized_call['question']
            self.previous = self.authorized_call['previous']

    def require_access(self, profile: Author, name: str, args: dict[str, object]) -> None:
        """Raise SecretRequired unless the recognized or verified person owns the operation."""
        recognized = self.verified_profile or self.store.by_speaker(self.speaker)
        if recognized and recognized['id'] == profile['id']:
            return
        if name == 'calendario':
            # Transfer ownership of the pending operation to this turn's identity challenge.
            self.calendar_committed()
        if not profile.get('secret_verifier'):
            raise PeopleError(localized("workflow.this_profile_requires_a_recognized_voice", spoken=True))
        raise SecretRequired(profile, dict(name=name, args=args), self.question, self.previous, self.session_id)

    @staticmethod
    def name_question(profile: Author) -> str:
        """Ask the user to confirm the suggested person's display name."""
        return localized("people.suggestion", spoken=True, name=profile["name"])

    def refresh_actor(self) -> None:
        """Recheck voice identification before using a profile in a protected operation."""
        recognized = self.store.by_speaker(self.speaker)
        if recognized:
            self.actor = recognized

    def state(self) -> SessionState:
        """Read the pending identity requests for this conversation."""
        return self.store.session(self.session_id)

    def writing_preferences(self) -> str:
        """Return profile context only for a recognized or explicitly verified speaker."""
        store: PeopleStore = self.store
        recognized = store.by_speaker(self.speaker)
        if self.verified_profile and recognized and self.verified_profile['id'] != recognized['id']:
            return ''
        return store.context(recognized or self.verified_profile)

    def declared_name(self) -> str | None:
        """Extract an explicitly supplied name from the current utterance."""
        literal = self.question.strip(' .!')
        return normalized(literal) if self.store.by_name(literal) else spoken_identity(literal)

    def confirms_suggestion(self, profile: Author) -> bool:
        """Require affirmative evidence for a name suggestion before assigning identity."""
        value = normalized(self.question).strip(' .!,')
        if '?' in value or re.search(r'\b(nao|nunca|talvez|no|not|never|maybe)\b', value):
            return False
        if value in ('yes','correct','that is me','yes that is me','sim','sou eu','sim sou eu','sim, sou eu','isso','isso mesmo','exatamente','correto','pode confirmar'):
            return True
        literal = spoken_identity(self.question)
        if not re.match(r'^(?:sim|yes)\b', value) or not literal:
            return False
        named = self.store.by_name(literal)
        if named:
            return named['id'] == profile['id']
        return any(p['id'] == profile['id'] for p in self.store.similar_names(literal))

    def identity_reply_name(self) -> str | None:
        """Resolve a name or confirmed suggestion for a pending identity question."""
        state = self.state()
        previous = normalized(self.previous).strip(' .!?')
        generic_question = previous in (
            'who is speaking', 'who is requesting the removal', 'who is creating this event', 'what is your name',
            'quem esta falando', 'quem fala', 'qual e o seu nome', 'qual seu nome',
            'quem esta solicitando a remocao', 'quem esta pedindo a remocao',
            'quem esta criando esse evento', 'quem esta criando esses eventos',
            'qual e o nome de quem esta criando o evento',
        )
        asked = ((bool(state.get('calendar_prompt')) and normalized(self.previous) == normalized(state['calendar_prompt']))
                 if state.get('calendar_request') else generic_question)
        if not asked:
            return None
        declared = self.declared_name()
        if declared:
            return declared
        suggested = self.store.by_name(state.get('author_suggestion'))
        if (suggested and normalized(self.previous) == normalized(self.name_question(suggested))
                and self.confirms_suggestion(suggested)):
            name = suggested['name']
            return name if isinstance(name, str) else None
        return None

    def pending_identity_path(self, prompt: str | None = None) -> str | None:
        """Match the prior identity prompt to the calendar or notification branch that owns it."""
        state = self.state()
        candidate = normalized(self.previous if prompt is None else prompt)
        for key, path in (('calendar', 'tools.people'), ('notification', 'tools.notifications')):
            stored = state.get(f'{key}_prompt')
            if (state.get(f'{key}_request') and isinstance(stored, str) and stored
                    and candidate == normalized(stored)):
                return path
        return None

    def pending_identity_call(self) -> ToolCall | None:
        """Resume the matching pending identity operation with this turn's supplied name."""
        path = self.pending_identity_path()
        if path == 'tools.people':
            name = self.identity_reply_name()
            if name:
                return ToolCall(AUTHOR_FUNCTION, {'nome': name})
        elif path == 'tools.notifications':
            arguments = self.notification_identity_call()
            if arguments:
                return ToolCall(NOTIFICATION_FUNCTION, arguments)
        return None

    def settings_snapshot(self, person_id: str = '') -> dict[str, object]:
        """Build terminal settings for the selected person or the current notification target."""
        from xupon.features.reminders.settings import snapshot
        return snapshot(self.store, person_id or self.settings_person)

    def clear_notification_identity(self) -> None:
        """Remove the session's pending notification identity request and prompt."""
        def clear(state: SessionState) -> None:
            """Remove only notification keys so a pending calendar request survives."""
            state.pop('notification_request', None)
            state.pop('notification_prompt', None)
            state.pop('notification_suggestion', None)
        self.store.session(self.session_id, clear)

    def notification_identity_call(self) -> dict[str, object] | None:
        """Recover notification arguments after an identity answer."""
        state = self.state()
        if (not state.get('notification_request') or not state.get('notification_prompt')
                or normalized(self.previous) != normalized(state['notification_prompt'])):
            return None
        name = self.declared_name()
        suggested = self.store.by_name(state.get('notification_suggestion'))
        if (suggested and normalized(self.previous) == normalized(self.name_question(suggested))
                and (self.confirms_suggestion(suggested)
                     or re.search(r'\b(nao|nunca|no|not|never)\b', normalized(self.question)))):
            name = suggested['name']
        return dict(state['notification_request'], nome=name) if name else None

    def show_notification_settings(self, arguments: dict[str, object]) -> str:
        """Select an identified profile or ask whose settings should be opened."""
        question = localized("ntfy.person", spoken=True)
        state = self.state()
        suggested = self.store.by_name(state.get('notification_suggestion'))
        asked = (suggested and state.get('notification_request')
                 and normalized(self.previous) == normalized(state.get('notification_prompt', ''))
                 and normalized(self.previous) == normalized(self.name_question(suggested)))
        confirmed = suggested is not None and asked and self.confirms_suggestion(suggested)
        name = self.declared_name() or arguments.get('nome')
        # Confira o nome na fala, mesmo se o modelo corrigir a grafia sozinho.
        declared = (isinstance(name, str) and bool(name)
                    and not re.search(r'\b(nao|nunca|no|not|never)\b', normalized(self.question))
                    and (spoken_identity(self.question) == normalized(name)
                         or re.search(r'(?<!\w)' + re.escape(normalized(name)) + r'(?!\w)', normalized(self.question))))
        named = suggested if confirmed else self.store.by_name(name) if declared else None
        self.clear_notification_identity()
        if self.actor and named and self.actor['id'] != named['id']:
            return localized("ntfy.person_mismatch", spoken=True)
        profile = self.actor or named
        if profile:
            self.require_access(profile, NOTIFICATION_FUNCTION, arguments)
            self.settings_person = profile['id']
            self.store.session(self.session_id, lambda s: s.update({'notification_person': profile['id']}))
            return localized("workflow.opened_ntfy_settings_for_subscribe_to", spoken=True, value=profile['name'])
        suggestion = None
        if declared and isinstance(name, str):
            matches = self.store.similar_names(name)
            if len(matches) == 1:
                suggestion = matches[0]['name']
                question = self.name_question(matches[0])
            elif matches:
                question = localized("workflow.i_found_similar_names", spoken=True) + ', '.join(p['name'] for p in matches) + localized("workflow.which_one_is_yours", spoken=True)
            else:
                question = localized("ntfy.unknown_name", spoken=True)
        self.store.session(self.session_id, lambda s: s.update({
            'notification_request': {'acao': 'mostrar_configuracao'},
            'notification_prompt': question, 'notification_suggestion': suggestion}))
        return question

    def declarations(self) -> list[dict[str, object]]:
        """Expose the identity-dependent tools available for this turn."""
        result = [NOTIFICATION_DECLARATION] if self.requested_notification_action() else []
        if self.state().get('calendar_request'):
            result.append(AUTHOR_DECLARATION)
        return result

    def requested_notification_action(self) -> str | None:
        """Recognize an answer to an active notification prompt before offering notification tools."""
        text = normalized(self.question)
        about_notifications = re.search(r'\b(?:ntfy|n[ -]t[ -]f[ -][iy]|notificac(?:ao|oes)|notifications?)\b', text)
        if not about_notifications:
            if (normalized(self.previous).strip() in ('voce recebeu a notificacao de teste no ntfy?', 'did you receive the ntfy test notification?')
                    and text.strip(' .!') in ('yes', 'yes i received it', 'yes i did', 'sim', 'sim recebi', 'sim, recebi', 'recebi sim', 'recebi', 'chegou')):
                return 'confirmar_recebimento'
            return None
        if re.search(r'\b(?:nao|nunca|talvez|no|not|never|maybe|didn.t|haven.t)\b', text):
            return None
        if '?' not in text and re.search(r'\b(?:recebi|recebeu|chegou|recebida|recebido|received|got)\b', text):
            return 'confirmar_recebimento'
        if (re.search(r'\b(?:teste|test)\b', text)
                and re.search(r'\b(?:reenvie|reenviar|reenvia|enviar|envie|envia|mande|mandar|manda|agende|agendar|resend|send|schedule)\b', text)):
            return 'reenviar_teste'
        if (re.search(r'\b(?:abra|abre|abrir|mostre|mostra|mostrar|exiba|exibir|ver|configurar|configure|configura|show|open|view|set up)\b', text)
                or re.search(r'\b(?:me cadastrar|fazer (?:o |meu )?cadastro) n[oa] (?:app |aplicativo )?ntfy\b', text)):
            return 'mostrar_configuracao'
        return None

    def instruction(self) -> str:
        """Describe the current identity and available actions to the tool-selection model."""
        state = self.state()
        people = [{'id': p['id'], 'nome': p['name'], 'ntfy': p['notifications'].get('status', 'not_configured')}
                  for p in self.store.profiles()]
        payload = {'figuras_cadastradas': people,
                   'locutor_reconhecido': self.actor['name'] if self.actor else None,
                   'pedido_aguardando_autor': state.get('calendar_request'),
                   'nome_aguardando_confirmacao': state.get('author_suggestion'),
                   'pessoa_do_cadastro_ntfy': state.get('notification_person')}
        context = self.store.context(self.actor)
        if context:
            payload['contexto_da_pessoa'] = context
        return (localized("people.routing", spoken=True, timezone=regional().timezone)
                + json.dumps(payload, ensure_ascii=False))

    def guard_calendar(self, args: dict[str, object]) -> tuple[Profile | None, str]:
        """Return the authorized actor or store a pending operation and ask for its owner."""
        self.refresh_actor()
        if self.actor:
            return self.actor, ''
        identity_reply = self.identity_reply_name()
        removing = args['acao'] in ('remover', 'remover_todos')
        question = (localized("people.which_remover", spoken=True) if removing else
                    localized("people.which_creators", spoken=True) if args['acao'] == 'criar_lote' else localized("people.which_creator", spoken=True))
        def pending(state: SessionState) -> None:
            """Save the calendar request and clear any superseded name suggestion."""
            state.update({'calendar_request': args, 'calendar_prompt': question})
            state.pop('author_suggestion', None)
        self.store.session(self.session_id, pending)
        if identity_reply:
            _, profile, reply = self.supply_author({'nome':identity_reply})
            if reply:
                self.identity_prompt(reply)
            return profile, reply
        return None, question

    def identity_prompt(self, reply: str) -> None:
        """Associate the exact clarification text with the pending calendar request."""
        if self.state().get('calendar_request'):
            self.store.session(self.session_id, lambda s: s.update({'calendar_prompt': reply}))

    def supply_author(self, arguments: dict[str, object]) -> tuple[dict[str, object] | None, Profile | None, str]:
        """Resolve a supplied author or request clarification; preserve pending arguments until commit."""
        self.refresh_actor()
        if (not isinstance(arguments, dict) or set(arguments) != {'nome'}
                or not isinstance(arguments['nome'], str) or not 1 <= len(arguments['nome']) <= 80):
            raise PeopleError(localized("workflow.what_is_the_name_of_the", spoken=True))
        state = self.state()
        pending = state.get('calendar_request')
        if not pending:
            return None, None, localized("people.no_pending", spoken=True)
        removing = pending['acao'] in ('remover', 'remover_todos')
        identity_question = localized("people.which_remover", spoken=True) if removing else localized("people.creator_name", spoken=True)
        name, question = normalized(arguments['nome']), normalized(self.question)
        suggested = self.store.by_name(state.get('author_suggestion'))
        confirmed = False
        if suggested:
            asked = normalized(self.previous).strip() == normalized(self.name_question(suggested))
            # A confirmation applies to the name shown in the stored question, including when the
            # model rewrites the argument.
            confirmed = suggested is not None and asked and self.confirms_suggestion(suggested)
            if re.search(r'\b(nao|nunca|no|not|never)\b', question) or not asked:
                self.store.session(self.session_id, lambda s: s.pop('author_suggestion', None))
            if asked and re.search(r'\b(nao|nunca|no|not|never)\b', question):
                return None, None, identity_question
        # Use the spoken spelling when the model suggests another name. Accept only an explicit
        # introduction or a standalone name for this recovery.
        spoken = self.declared_name()
        if spoken and not confirmed:
            name = spoken
        declared = spoken == name or re.match(r'^(?:(?:eu )?sou |meu nome e |aqui e |e |quem esta criando e )?(?:o |a )?'
                            + re.escape(name) + r'(?:[.! ,]*$|[, ]+(?:pode|pode sim|sim)\b)', question)
        if ((not declared and not confirmed
             and not (self.actor and name == normalized(self.actor['name'])))
                or re.search(r'\b(nao|nunca|no|not|never)\b', question)):
            return None, None, identity_question
        profile = suggested if confirmed else self.store.by_name(name)
        if not profile:
            matches = self.store.similar_names(name)
            self.store.session(self.session_id, lambda s: s.pop('author_suggestion', None))
            if len(matches) == 1:
                self.store.session(self.session_id, lambda s: s.update({'author_suggestion': matches[0]['name']}))
                return None, None, self.name_question(matches[0])
            if matches:
                names = ', '.join(p['name'] for p in matches)
                return None, None, localized("workflow.i_found_similar_names_which_one", spoken=True, names=names)
            return None, None, (localized("workflow.i_do_not_recognize_that_name", spoken=True)
                                + (localized("workflow.removing_events", spoken=True) if removing else localized("workflow.creating_an_event", spoken=True)))
        if self.actor and self.actor['id'] != profile['id']:
            return None, None, localized("workflow.your_voice_was_identified_as_but", spoken=True, value=self.actor['name'])
        self.actor = profile
        return pending, profile, ''

    def calendar_committed(self) -> None:
        """Clear calendar identity state once its operation has completed."""
        def clear(state: SessionState) -> None:
            """Remove the committed calendar request, prompt and author suggestion together."""
            state.pop('calendar_request', None)
            state.pop('author_suggestion', None)
            state.pop('calendar_prompt', None)
        self.store.session(self.session_id, clear)

    async def after_creation(self, profile: Profile) -> str:
        """Start notification onboarding for a newly committed event's author."""
        self.store.session(self.session_id, lambda s: s.update({'notification_person': profile['id']}))
        return await self.workflow.notifications.start(profile)

    async def notification(self, arguments: dict[str, object], *, routed: bool = False) -> str:
        """Route notification setup, test and confirmation through the selected person's profile."""
        self.settings_person = ''
        self.refresh_actor()
        if (not isinstance(arguments, dict) or set(arguments) - {'acao', 'nome'}
                or arguments.get('acao') not in ('mostrar_configuracao', 'confirmar_recebimento', 'reenviar_teste')):
            raise PeopleError(localized("workflow.i_could_not_understand_the_notification", spoken=True))
        if arguments['acao'] == 'mostrar_configuracao':
            return self.show_notification_settings(arguments)
        name = arguments.get('nome')
        named = self.store.by_name(name) if name else None
        if name and not named:
            return localized("ntfy.unknown_name", spoken=True)
        contextual_id = self.actor['id'] if self.actor else self.state().get('notification_person')
        if (isinstance(name, str) and name and named and named['id'] != contextual_id
                and not re.search(r'(?<!\w)' + re.escape(normalized(name)) + r'(?!\w)', normalized(self.question))):
            return localized("workflow.whose_notification_settings_should_i_open", spoken=True)
        if self.actor and named and self.actor['id'] != named['id']:
            return localized("ntfy.person_mismatch", spoken=True)
        profile = self.actor or named or self.store.get(self.state().get('notification_person', ''))
        if not profile:
            return localized("ntfy.which_person", spoken=True)
        self.require_access(profile, NOTIFICATION_FUNCTION, arguments)
        self.settings_person = profile['id']
        self.store.session(self.session_id, lambda s: s.update({'notification_person': profile['id']}))
        if arguments['acao'] == 'confirmar_recebimento':
            if routed:
                return self.workflow.notifications.confirm_receipt(profile)
            return self.workflow.notifications.confirm(profile, self.question, self.previous)
        if profile['notifications'].get('status') == 'confirmed':
            return localized("workflow.notifications_for_are_already_confirmed", spoken=True, value=profile['name'])
        return await self.workflow.notifications.start(profile, retry=True)

    def notification_completed(self, action: object) -> bool:
        """Check stored notification state before recording that an action completed."""
        if not self.settings_person:
            return False
        profile = self.store.get(self.settings_person)
        if not profile:
            return False
        if action == 'mostrar_configuracao':
            return True
        confirmed = profile['notifications'].get('status') == 'confirmed'
        if action == 'confirmar_recebimento':
            return bool(confirmed)
        if action == 'reenviar_teste':
            test = self.store.notification_test(self.settings_person)
            return bool(confirmed or test.get('status') == 'scheduled' and test.get('test_id'))
        return False
