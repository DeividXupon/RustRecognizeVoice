"""Schedule the notification test and record receipt once the user confirms it."""

import asyncio
import re
import time
from collections.abc import Callable
from datetime import datetime
from zoneinfo import ZoneInfo

from xupon.bootstrap.regional import message as phrase, regional
from xupon.features.people.profiles import PeopleStore, normalized
from xupon.features.people.records import NotificationProfile, NotificationState, TestState
from xupon.features.reminders.delivery import DeliveryError, NotificationTestPublisher

SERVER = 'https://ntfy.sh'
DELAY_SECONDS = 600
TEST_MESSAGE = phrase("ntfy.test", spoken=True)
LETTERS = {'a': 'á', 'b': 'bê', 'c': 'cê', 'd': 'dê', 'e': 'é', 'f': 'efe', 'g': 'gê',
           'h': 'agá', 'i': 'i', 'j': 'jota', 'k': 'cá', 'l': 'ele', 'm': 'eme', 'n': 'ene',
           'o': 'ó', 'p': 'pê', 'q': 'quê', 'r': 'erre', 's': 'esse', 't': 'tê', 'u': 'u',
           'v': 'vê', 'w': 'dáblio', 'x': 'xis', 'y': 'ípsilon', 'z': 'zê',
           '-': 'hífen', '0': 'zero', '1': 'um', '2': 'dois', '3': 'três', '4': 'quatro',
           '5': 'cinco', '6': 'seis', '7': 'sete', '8': 'oito', '9': 'nove'}

if regional().speech_code == "en":
    LETTERS = {"-": "hyphen", **dict(zip("0123456789", ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")))}


class NtfyOnboarding:
    """Manage the full subscription test and require explicit confirmation after its scheduled delivery."""
    def __init__(self, store: PeopleStore, publisher: NotificationTestPublisher,
                 clock: Callable[[], float] = time.time) -> None:
        """Bind durable profiles, test delivery and the epoch clock used for eligibility."""
        self.store, self.publisher, self.clock = store, publisher, clock

    async def start(self, profile: NotificationProfile, retry: bool = False) -> str:
        """Claim or reuse one pending test and return localized subscription instructions."""
        claimed = False
        due = int(self.clock()) + DELAY_SECONDS
        def claim(state: NotificationState, test: TestState) -> None:
            """Reserve a test only if a recent or uncertain delivery does not already own the slot."""
            nonlocal claimed
            if state.get('status') == 'confirmed':
                return
            if (test.get('status') == 'scheduling'
                    and self.clock() < test.get('scheduled_for', 0) - DELAY_SECONDS + 30):
                return
            if test.get('status') == 'uncertain' and not retry:
                return
            if test.get('status') == 'scheduled' and self.clock() < test.get('scheduled_for', 0):
                return
            test.update({'status': 'scheduling', 'scheduled_for': due, 'test_id': ''})
            claimed = True
        profile, test = self.store.update_notification_state(profile['id'], claim)
        state = profile['notifications']
        if not claimed:
            if state.get('status') == 'confirmed':
                return phrase("ntfy.ready", spoken=True) if retry else ''
            if test.get('status') == 'scheduling':
                return self.instructions(profile, phrase("ntfy.busy", spoken=True))
            if test.get('status') == 'scheduled':
                when = datetime.fromtimestamp(test['scheduled_for'], ZoneInfo(regional().timezone)).strftime('%d/%m às %H:%M' if regional().speech_code == "pt" else '%Y-%m-%d %H:%M')
                return self.instructions(profile, phrase("ntfy.already_scheduled", spoken=True, when=when, zone=regional().timezone))
            if test.get('status') == 'uncertain':
                return self.instructions(profile, phrase("ntfy.uncertain", spoken=True))
            return ''
        topic = state['topic']
        try:
            receipt = await self.publisher.schedule_test(topic, TEST_MESSAGE, phrase("ntfy.test_title", spoken=True), due)
            def scheduled(state: NotificationState, test: TestState) -> None:
                """Persist acknowledgement only for the still-current subscription topic."""
                if state['topic'] == topic and test.get('scheduled_for') == due:
                    test.update({'status': 'scheduled', 'test_id': receipt.test_id, 'scheduled_for': receipt.scheduled_for})
            self.store.update_notification_state(profile['id'], scheduled)
        except asyncio.CancelledError:
            self.store.update_notification_state(profile['id'], lambda s,t: t.update({'status': 'uncertain'}) if s['topic'] == topic else None)
            raise
        except (DeliveryError, ValueError, TypeError):
            self.store.update_notification_state(profile['id'], lambda s,t: t.update({'status': 'uncertain'}) if s['topic'] == topic else None)
            return self.instructions(profile, phrase("ntfy.resend", spoken=True))
        return self.instructions(profile, phrase("ntfy.scheduled", spoken=True))

    @staticmethod
    def instructions(profile: NotificationProfile, test_status: str) -> str:
        """Explain the specific person's topic, subscription steps and current test status."""
        topic = profile['notifications']['topic']
        spelled = ', '.join(LETTERS.get(char, char) for char in topic)
        if regional().speech_catalog == "en":
            return (f"{profile['name']}, install ntfy and subscribe to topic {topic} on ntfy.sh. "
                    f"Spelling: {spelled}. {test_status} When it arrives, say: I received the test notification.")
        return (f'{profile["name"]}, baixe o aplicativo ntfy e adicione o tópico {topic} no servidor ntfy.sh. '
                f'Sem espaços, em letras minúsculas, com os hífens e os seis dígitos: {spelled}. '
                f'{test_status} '
                'Quando chegar, diga: recebi a notificação de teste. '
                'Se não tiver entendido alguma coisa, por favor, me pergunte. '
                'É importante configurar isso no celular para receber minhas atualizações.')

    def confirm(self, profile: NotificationProfile, text: str, previous: str = '', source: str = 'voice') -> str:
        """Interpret explicit test receipt and request clarification for inconclusive wording."""
        value = normalized(text)
        explicit = bool(re.search(r'\b(recebi|chegou|recebida|recebido|received|got)\b', value)
                        and re.search(r'\b(notificacao|ntfy|teste|test|notification)\b', value))
        yes = value.strip(' .!') in ('yes', 'yes i did', 'yes i received it', 'sim', 'sim recebi', 'sim, recebi', 'recebi sim', 'recebi', 'chegou')
        asked = normalized(previous).strip() in ('voce recebeu a notificacao de teste no ntfy?', 'did you receive the ntfy test notification?')
        if (not (explicit or (yes and asked)) or '?' in text
                or re.search(r'\b(nao|nunca|talvez|se|no|not|never|maybe|if|didn.t|haven.t)\b', value)):
            return phrase("ntfy.question", spoken=True)
        return self.confirm_receipt(profile, source)

    def confirm_receipt(self, profile: NotificationProfile, source: str = 'voice') -> str:
        """Require an eligible delivered test before recording its confirmation source."""
        message = ''
        def update(state: NotificationState, test: TestState) -> None:
            """Update durable confirmation and test state under the same store lock."""
            nonlocal message
            if state.get('status') == 'confirmed':
                message = phrase("ntfy.confirmed_before", spoken=True, name=profile['name'])
            elif test.get('status') != 'scheduled' or not test.get('test_id'):
                message = phrase("ntfy.no_test", spoken=True)
            elif self.clock() < test.get('scheduled_for', float('inf')):
                message = phrase("ntfy.not_yet", spoken=True)
            else:
                state.update({'status': 'confirmed', 'confirmed_at': int(self.clock()), 'confirmation_source': source})
                message = phrase("ntfy.confirmed", spoken=True, name=profile['name'], topic=state['topic'])
        self.store.update_notification_state(profile['id'], update)
        return message
