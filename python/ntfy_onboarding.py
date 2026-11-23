"""Teste neutro agendado no ntfy; o recebimento só é confirmado pela pessoa."""

import asyncio
from datetime import datetime
import re
import time
from zoneinfo import ZoneInfo

import httpx

from people import PeopleError, normalized

SERVER = 'https://ntfy.sh'
DELAY_SECONDS = 600
TEST_MESSAGE = 'Teste de notificações do Xupon. Se recebeu esta mensagem, diga ao Xupon: recebi a notificação de teste.'
LETTERS = {'a': 'á', 'b': 'bê', 'c': 'cê', 'd': 'dê', 'e': 'é', 'f': 'efe', 'g': 'gê',
           'h': 'agá', 'i': 'i', 'j': 'jota', 'k': 'cá', 'l': 'ele', 'm': 'eme', 'n': 'ene',
           'o': 'ó', 'p': 'pê', 'q': 'quê', 'r': 'erre', 's': 'esse', 't': 'tê', 'u': 'u',
           'v': 'vê', 'w': 'dáblio', 'x': 'xis', 'y': 'ípsilon', 'z': 'zê',
           '-': 'hífen', '0': 'zero', '1': 'um', '2': 'dois', '3': 'três', '4': 'quatro',
           '5': 'cinco', '6': 'seis', '7': 'sete', '8': 'oito', '9': 'nove'}


class NtfyOnboarding:
    def __init__(self, store, transport=None, clock=time.time):
        self.store, self.transport, self.clock = store, transport, clock

    async def start(self, profile, retry=False):
        claimed = False
        due = int(self.clock()) + DELAY_SECONDS
        def claim(state, test):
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
            test.update(status='scheduling', scheduled_for=due, test_id='')
            claimed = True
        profile, test = self.store.update_notification_state(profile['id'], claim)
        state = profile['notifications']
        if not claimed:
            if state.get('status') == 'confirmed':
                return 'O recebimento já está confirmado. Não é necessário configurar novamente.' if retry else ''
            if test.get('status') == 'scheduling':
                return self.instructions(profile, 'Já estou preparando o teste. Aguarde a confirmação do agendamento.')
            if test.get('status') == 'scheduled':
                when = datetime.fromtimestamp(test['scheduled_for'], ZoneInfo('America/Sao_Paulo')).strftime('%d/%m às %H:%M')
                return self.instructions(profile, f'O teste já está agendado para {when}, horário de São Paulo. Seu cadastro ainda precisa de confirmação.')
            if test.get('status') == 'uncertain':
                return self.instructions(profile, 'Ainda não consegui confirmar o agendamento do teste. Peça para reenviar quando terminar a configuração.')
            return ''
        topic = state['topic']
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=httpx.Timeout(10, connect=5),
                                         follow_redirects=False) as client:
                response = await client.post(SERVER + '/' + topic, content=TEST_MESSAGE.encode('utf-8'),
                                             headers={'Title': 'Xupon - teste de notificacoes',
                                                      'At': str(due), 'Content-Type': 'text/plain; charset=utf-8'})
                if response.status_code != 200:
                    raise ValueError()
                data = response.json()
                if (not isinstance(data, dict) or data.get('topic') != topic
                        or not isinstance(data.get('id'), str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', data['id'])
                        or type(data.get('time')) is not int or abs(data['time'] - due) > 5):
                    raise ValueError()
            def scheduled(state, test):
                if state['topic'] == topic and test.get('scheduled_for') == due:
                    test.update(status='scheduled', test_id=data['id'], scheduled_for=data['time'])
            self.store.update_notification_state(profile['id'], scheduled)
        except asyncio.CancelledError:
            self.store.update_notification_state(profile['id'], lambda s,t: t.update(status='uncertain') if s['topic'] == topic else None)
            raise
        except (httpx.HTTPError, ValueError, TypeError):
            self.store.update_notification_state(profile['id'], lambda s,t: t.update(status='uncertain') if s['topic'] == topic else None)
            return self.instructions(profile, 'Ainda não consegui confirmar o agendamento do teste no ntfy. '
                                     'Você pode pedir para reenviar o teste mais tarde.')
        return self.instructions(profile, 'Agendei uma notificação de teste para daqui a dez minutos.')

    @staticmethod
    def instructions(profile, test_status):
        topic = profile['notifications']['topic']
        spelled = ', '.join(LETTERS.get(char, char) for char in topic)
        return (f'{profile["name"]}, baixe o aplicativo ntfy e adicione o tópico {topic} no servidor ntfy.sh. '
                f'Sem espaços, em letras minúsculas, com os hífens e os seis dígitos: {spelled}. '
                f'{test_status} '
                'Quando chegar, diga: recebi a notificação de teste. '
                'Se não tiver entendido alguma coisa, por favor, me pergunte. '
                'É importante configurar isso no celular para receber minhas atualizações.')

    def confirm(self, profile, text, previous='', source='voice'):
        value = normalized(text)
        explicit = bool(re.search(r'\b(recebi|chegou|recebida|recebido)\b', value)
                        and re.search(r'\b(notificacao|ntfy|teste)\b', value))
        yes = value.strip(' .!') in ('sim', 'sim recebi', 'sim, recebi', 'recebi sim', 'recebi', 'chegou')
        asked = normalized(previous).strip() == 'voce recebeu a notificacao de teste no ntfy?'
        if (not (explicit or (yes and asked)) or '?' in text
                or re.search(r'\b(nao|nunca|talvez|se)\b', value)):
            return 'Você recebeu a notificação de teste no ntfy?'
        message = ''
        def update(state, test):
            nonlocal message
            if state.get('status') == 'confirmed':
                message = f'As notificações de {profile["name"]} já estão confirmadas.'
            elif test.get('status') != 'scheduled' or not test.get('test_id'):
                message = 'Não há um teste agendado confirmado para essa pessoa. Peça para enviar o teste primeiro.'
            elif self.clock() < test.get('scheduled_for', float('inf')):
                message = 'O teste ainda está agendado para mais tarde. Confirme depois que a notificação chegar.'
            else:
                state.update(status='confirmed', confirmed_at=int(self.clock()), confirmation_source=source)
                message = f'Recebimento confirmado, {profile["name"]}. Salvei o tópico {state["topic"]} no seu perfil; não vou pedir esse cadastro novamente.'
        self.store.update_notification_state(profile['id'], update)
        return message
