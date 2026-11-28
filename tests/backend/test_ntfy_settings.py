import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock

import httpx

from people_fixtures import PeopleWorkflowFixture, populate, recording_publisher
from xupon.adapters.notifications.ntfy.onboarding import NtfyTestPublisher
from xupon.features.people.profiles import PeopleError, PeopleStore
from xupon.features.people.workflow import NOTIFICATION_FUNCTION, PeopleWorkflow
from xupon.features.reminders.delivery import DeliveryError
from xupon.features.reminders.onboarding import NtfyOnboarding
from xupon.features.reminders.settings import NtfySettings


class SettingsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.clock = [2000.0]
        self.store = populate(PeopleStore(Path(self.folder.name), clock=lambda:self.clock[0]))
        self.sent = []
        self.notifications = NtfyOnboarding(self.store, recording_publisher(self.sent), lambda: self.clock[0])
        self.settings = NtfySettings(self.store,self.notifications)

    async def test_opening_and_refreshing_do_not_send_tests_or_confirm_profiles(self):
        for _ in range(2):
            data, message = await self.settings.execute('view')
            self.assertEqual(data['people'],[])
            self.assertFalse(any(p['can_confirm'] for p in data['people']))
            self.assertIn('de quem',message)
        self.assertEqual(self.sent,[])

    async def test_screen_only_returns_requested_person_and_has_no_intermediate_profile_state(self):
        data,_=await self.settings.execute('view','deivid')
        self.assertEqual([p['id'] for p in data['people']],['deivid'])
        self.assertRegex(data['people'][0]['topic'],r'^xupon-deivid-[0-9]{6}$')
        await self.settings.execute('test','deivid')
        state=self.store.get('deivid')['notifications']
        self.assertEqual(set(state),{'topic'})
        self.assertNotIn('pending',(self.store.directory/'deivid.md').read_text())
        self.assertEqual(self.store.notification_test('deivid')['status'],'scheduled')
        self.clock[0]=2601
        await self.settings.execute('confirm','deivid')
        self.assertEqual(self.store.get('deivid')['notifications']['status'],'confirmed')
        self.assertNotIn('scheduled_for',self.store.get('deivid')['notifications'])

    async def test_test_button_schedules_once_and_receipt_button_checks_due_time(self):
        data,_ = await self.settings.execute('test','jessica')
        self.assertEqual(data['selected'],'jessica')
        self.assertEqual(data['people'][0]['status'],'not_configured')
        self.assertEqual(int(self.sent[0].headers['At']),2600)
        await self.settings.execute('test','jessica')
        self.assertEqual(len(self.sent),1)
        data,message=await self.settings.execute('confirm','jessica')
        self.assertIn('mais tarde',message)
        self.assertEqual(data['people'][0]['status'],'not_configured')
        self.clock[0]=2601
        data,_=await self.settings.execute('view','jessica')
        self.assertTrue(data['people'][0]['can_confirm'])
        data,_=await self.settings.execute('confirm','jessica')
        self.assertEqual(data['people'][0]['status'],'confirmed')
        self.assertEqual(PeopleStore(self.store.directory).get('jessica')['notifications']['status'],'confirmed')
        self.assertNotIn('status',self.store.get('deivid')['notifications'])

    async def test_invalid_action_or_unknown_person_never_publish(self):
        for action, person in [('delete','deivid'),('test','unknown'),('confirm','')]:
            with self.assertRaises(PeopleError):
                await self.settings.execute(action,person)
        self.assertEqual(self.sent,[])

    async def test_click_during_voice_onboarding_does_not_schedule_a_second_test(self):
        self.store.update_notification_state('deivid',lambda s,t:t.update(status='scheduling',scheduled_for=2600))
        _,message=await self.settings.execute('test','deivid')
        self.assertIn('Já estou preparando',message)
        self.assertEqual(self.sent,[])

    async def test_network_error_is_shown_without_claiming_test_is_scheduled(self):
        self.notifications.publisher = NtfyTestPublisher(httpx.MockTransport(lambda r: httpx.Response(503)))
        data,message=await self.settings.execute('test','deivid')
        self.assertEqual(data['people'][0]['status'],'not_configured')
        self.assertEqual(data['people'][0]['test_status'],'uncertain')
        self.assertIn('não consegui confirmar',message)
        self.assertNotIn('evento está salvo',message)
        self.assertFalse(data['people'][0]['can_confirm'])

    async def test_publisher_requires_valid_topic_id_and_scheduled_time(self):
        receipt = dict(id="abc-_42", topic="sample", time=2600)
        for override in ({"id": "bad/id"}, {"topic": "other"}, {"time": True}, {"time": 2606}):
            with self.subTest(override=override), self.assertRaises(DeliveryError):
                publisher = NtfyTestPublisher(httpx.MockTransport(
                    lambda _: httpx.Response(200, json={**receipt, **override})))
                await publisher.schedule_test("sample", "test", "Test", 2600)
        publisher = NtfyTestPublisher(httpx.MockTransport(lambda _: httpx.Response(200, json=receipt)))
        accepted = await publisher.schedule_test("sample", "test", "Test", 2605)
        self.assertEqual((accepted.test_id, accepted.scheduled_for), ("abc-_42", 2600))

    async def test_cancelled_publish_is_uncertain_and_never_retried_automatically(self):
        publisher = AsyncMock()
        publisher.schedule_test.side_effect = asyncio.CancelledError
        service = NtfyOnboarding(self.store, publisher, lambda: self.clock[0])
        profile = self.store.get('deivid')
        with self.assertRaises(asyncio.CancelledError):
            await service.start(profile)
        self.assertEqual(self.store.notification_test('deivid')['status'], 'uncertain')
        await service.start(profile)
        publisher.schedule_test.assert_awaited_once()


class VoiceNotificationTests(PeopleWorkflowFixture):
    async def test_confirmation_requires_due_time_positive_receipt_and_correct_person(self):
        await self.route('calendario',self.args,'Crie almoço',{'phase':'known','speaker_id':'Deivid-Souza'})
        request={'acao':'confirmar_recebimento'}
        output,_=await self.route(NOTIFICATION_FUNCTION,request,'Recebi a notificação')
        self.assertIn('mais tarde',self.text(output))
        self.clock[0]=2601
        output,_=await self.route(NOTIFICATION_FUNCTION,request,'Não recebi a notificação')
        self.assertNotIn('status',self.store.get('deivid')['notifications'])
        output,_=await self.route(NOTIFICATION_FUNCTION,{'acao':'confirmar_recebimento','nome':'Jessica'},
                                  'Jessica recebeu a notificação',{'phase':'known','speaker_id':'Deivid-Souza'})
        self.assertIn('não corresponde',self.text(output))
        self.assertNotIn('status',self.store.get('deivid')['notifications'])
        output,_=await self.route(NOTIFICATION_FUNCTION,request,'Recebi a notificação de teste')
        self.assertIn('Recebimento confirmado',self.text(output))
        self.assertEqual(PeopleStore(self.store.directory).get('deivid')['notifications']['status'],'confirmed')
        output,_=await self.route('calendario',dict(self.args,titulo='Outro'), 'Crie outro almoço',
                                  {'phase':'known','speaker_id':'Deivid-Souza'})
        self.assertNotIn('baixe',self.text(output))
        self.assertEqual(len(self.sent),1)

    async def test_failed_ntfy_does_not_undo_event_or_claim_test_sent(self):
        self.notifications.publisher = NtfyTestPublisher(httpx.MockTransport(lambda r: httpx.Response(503)))
        output,_=await self.route('calendario',self.args,'Crie almoço',{'phase':'known','speaker_id':'Deivid-Souza'})
        self.assertIn('Anotei',self.text(output))
        self.assertIn('não consegui confirmar',self.text(output))
        self.assertNotIn('Agendei',self.text(output))
        self.assertEqual(self.calendar.store.routing_snapshot()['total'],1)
        self.assertNotIn('status',self.store.get('deivid')['notifications'])

    async def test_ntfy_does_not_confirm_from_name_or_unrelated_receipt_or_generic_yes(self):
        await self.route('calendario',self.args,'Crie almoço',{'phase':'known','speaker_id':'Deivid-Souza'})
        self.clock[0]=2601
        for question,previous in [('Sou Deivid','Você se refere a Deivid?'),('Chegou',''),
                                  ('Recebi a encomenda',''),('Sim','O teste de notificação está agendado. Quer ajuda?')]:
            await self.route(NOTIFICATION_FUNCTION,{'acao':'confirmar_recebimento'},question,
                             history=[{'role':'model','text':previous}])
            state=self.store.get('deivid')['notifications']
            self.assertNotIn('status',state)
            self.assertFalse(state.get('confirmed_at'))
        await self.route(NOTIFICATION_FUNCTION,{'acao':'confirmar_recebimento'},'Sim',
                         history=[{'role':'model','text':'Você recebeu a notificação de teste no ntfy?'}])
        self.assertEqual(self.store.get('deivid')['notifications']['confirmation_source'],'voice')

    async def test_unregistered_profile_repeats_setup_without_duplicate_test_then_reschedules_after_due(self):
        speaker={'phase':'known','speaker_id':'Deivid-Souza'}
        await self.route('calendario',self.args,'Crie almoço',speaker)
        self.clock[0]+=120
        output,_=await self.route('calendario',dict(self.args,titulo='Jantar'),'Crie jantar',speaker)
        self.assertIn('baixe o aplicativo ntfy',self.text(output))
        self.assertIn('já está agendado',self.text(output))
        self.assertNotIn('daqui a dez minutos',self.text(output))
        self.assertEqual(len(self.sent),1)
        self.assertFalse(any(isinstance(x,dict) and x.get('event')=='ntfy' for x in output))
        self.clock[0]=2601
        output,_=await self.route('calendario',dict(self.args,titulo='Viagem'),'Crie viagem',speaker)
        self.assertIn('baixe o aplicativo ntfy',self.text(output))
        self.assertIn('daqui a dez minutos',self.text(output))
        self.assertEqual(len(self.sent),2)
        self.assertEqual(int(self.sent[-1].headers['At']),3201)
        self.assertNotIn('status',self.store.get('deivid')['notifications'])

    async def test_ntfy_ignores_unrequested_tool_calls(self):
        speaker = {'phase': 'known', 'speaker_id': 'Deivid-Souza'}
        for text in ('Quero me cadastrar', 'Abra a configuração', 'O que é ntfy?',
                     'Não abra a configuração do ntfy', 'Crie um evento chamado Notificações'):
            for action in ('mostrar_configuracao', 'reenviar_teste'):
                with self.subTest(text=text, action=action):
                    output, requests = await self.route(NOTIFICATION_FUNCTION, {'acao': action}, text, speaker)
                    self.assertFalse(any(isinstance(item, dict) for item in output))
                    declarations = requests[0]['tools'][0]['functionDeclarations']
                    self.assertNotIn(NOTIFICATION_FUNCTION, [tool['name'] for tool in declarations])
        self.assertEqual(self.sent, [])
        self.assertNotIn('notification_request', self.store.session(self.session))

    async def test_voice_can_open_settings_without_sending_or_confirming_a_test(self):
        output,_=await self.route(NOTIFICATION_FUNCTION,{'acao':'mostrar_configuracao'},'Abra a configuração do ntfy')
        panels=[x for x in output if isinstance(x,dict) and x.get('event')=='ntfy']
        self.assertEqual([x['phase'] for x in panels],['searching','done'])
        self.assertEqual(panels[-1]['data']['people'],[])
        self.assertEqual(self.sent,[])
        self.assertNotIn('status',self.store.get('deivid')['notifications'])

    async def test_settings_are_scoped_to_current_requester_not_previous_onboarding(self):
        self.store.session(self.session,lambda s:s.update(notification_person='jessica'))
        output,_=await self.route(NOTIFICATION_FUNCTION,{'acao':'mostrar_configuracao'},'Abra a configuração do ntfy',
                                  {'phase':'known','speaker_id':'Deivid-Souza'})
        panels=[x for x in output if isinstance(x,dict) and x.get('event')=='ntfy']
        self.assertEqual([p['id'] for p in panels[-1]['data']['people']],['deivid'])
        output,_=await self.route(NOTIFICATION_FUNCTION,{'acao':'mostrar_configuracao'},'Abra as notificações')
        self.assertIn('De quem',self.text(output))
        self.assertTrue(all(not x['data']['people'] for x in output if isinstance(x,dict) and x.get('event')=='ntfy'))
        output,_=await self.route(NOTIFICATION_FUNCTION,{'acao':'mostrar_configuracao','nome':'Jessica'},'Jessica',
                                  history=[{'role':'model','text':self.text(output)}])
        panels=[x for x in output if isinstance(x,dict) and x.get('event')=='ntfy']
        self.assertEqual([p['id'] for p in panels[-1]['data']['people']],['jessica'])
        self.assertEqual(self.sent,[])

    async def test_ntfy_identity_continuation_does_not_ask_model_again_or_confirm_registration(self):
        self.store.session(self.session, lambda s: s.update(notification_person='jessica'))
        output,_ = await self.route(NOTIFICATION_FUNCTION, {'acao':'mostrar_configuracao'}, 'Abra o ntfy')
        history = [{'role':'model','text':self.text(output)}]
        # Mesmo que o modelo escolhesse outra ação, não deve ser consultado para o nome.
        output,requests = await self.route(NOTIFICATION_FUNCTION, {'acao':'confirmar_recebimento'},
                                           'Eu, o David.', history=history)
        self.assertEqual(requests, [])
        self.assertEqual(self.text(output), 'Você se refere a Deivid?')
        self.assertTrue(all(not x['data']['people'] for x in output if isinstance(x,dict) and x.get('event')=='ntfy'))
        history.append({'role':'model','text':self.text(output)})
        self.people = PeopleWorkflow(PeopleStore(self.store.directory, clock=lambda:self.clock[0]), self.notifications)
        output,requests = await self.route(NOTIFICATION_FUNCTION, {'acao':'reenviar_teste'}, 'Sim', history=history)
        self.assertEqual(requests, [])
        self.assertIn('Abri a configuração do ntfy de Deivid', self.text(output))
        panels = [x for x in output if isinstance(x,dict) and x.get('event')=='ntfy']
        self.assertEqual([p['id'] for p in panels[-1]['data']['people']], ['deivid'])
        self.assertNotIn('notification_request', self.store.session(self.session))
        self.assertNotIn('status', self.store.get('deivid')['notifications'])
        self.assertEqual(self.sent, [])

    async def test_ntfy_exact_and_spelled_names_resume_directly(self):
        for name in ('Deivid', 'É o D-E-I-V-I-D, Deivid.', 'Eu sou a Jessica'):
            with self.subTest(name=name):
                output,_ = await self.route(NOTIFICATION_FUNCTION, {'acao':'mostrar_configuracao'}, 'Abra o ntfy')
                output,requests = await self.route(NOTIFICATION_FUNCTION, {'acao':'mostrar_configuracao'}, name,
                    history=[{'role':'model','text':self.text(output)}])
                self.assertEqual(requests, [])
                self.assertIn('Abri a configuração', self.text(output))
        self.assertEqual(self.sent, [])

    async def test_ntfy_declining_suggestion_does_not_show_any_profile(self):
        output,_ = await self.route(NOTIFICATION_FUNCTION, {'acao':'mostrar_configuracao','nome':'David'}, 'Abra a configuração do ntfy para David')
        self.assertEqual(self.text(output), 'Você se refere a Deivid?')
        output,requests = await self.route(NOTIFICATION_FUNCTION, {'acao':'mostrar_configuracao','nome':'Deivid'}, 'Não',
            history=[{'role':'model','text':self.text(output)}])
        self.assertEqual(requests, [])
        self.assertEqual(self.text(output), 'De quem é a configuração do ntfy?')
        self.assertTrue(all(not x['data']['people'] for x in output if isinstance(x,dict) and x.get('event')=='ntfy'))
        self.assertIsNone(self.store.session(self.session).get('notification_suggestion'))

    async def test_ntfy_identity_does_not_resume_after_topic_or_session_change(self):
        await self.route(NOTIFICATION_FUNCTION, {'acao':'mostrar_configuracao'}, 'Abra o ntfy')
        turn = await self.people.turn(self.session, None, 'Deivid', [{'role':'model','text':'Outro assunto.'}])
        self.assertIsNone(turn.notification_identity_call())
        self.assertNotIn('notification_request', turn.state())
        await self.route(NOTIFICATION_FUNCTION, {'acao':'mostrar_configuracao'}, 'Abra o ntfy')
        turn = await self.people.turn('b'*32, None, 'Deivid', [{'role':'model','text':'De quem é a configuração do ntfy?'}])
        self.assertIsNone(turn.notification_identity_call())

    async def test_ntfy_confirmed_name_cannot_override_recognized_speaker(self):
        output,_ = await self.route(NOTIFICATION_FUNCTION, {'acao':'mostrar_configuracao','nome':'Jessica'},
                                   'Abra a configuração do ntfy da Jessica', {'phase':'known','speaker_id':'Deivid-Souza'})
        self.assertIn('não corresponde', self.text(output))
        self.assertTrue(all(not x['data']['people'] for x in output if isinstance(x,dict) and x.get('event')=='ntfy'))
