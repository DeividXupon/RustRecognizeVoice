import asyncio
import json
from pathlib import Path
import tempfile
import unittest

import httpx

from calendar_service import CalendarError, CalendarService, CalendarStore, validate_arguments
from ntfy_onboarding import NtfyOnboarding
from people import PeopleStore, new_topic
from people_workflow import AUTHOR_FUNCTION, NOTIFICATION_FUNCTION, PeopleWorkflow
from test_research_routing import connection, event


class PeopleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.clock = [2000.0]
        self.store = PeopleStore(Path(self.folder.name) / 'people', clock=lambda: self.clock[0])
        self.sent = []
        def publish(request):
            self.sent.append(request)
            return httpx.Response(200, json={'id':'test-message', 'topic':request.url.path.strip('/'),
                                            'time':int(request.headers['At'])})
        self.notifications = NtfyOnboarding(self.store, httpx.MockTransport(publish), lambda: self.clock[0])
        self.people = PeopleWorkflow(self.store, self.notifications)
        self.calendar = CalendarService(CalendarStore(Path(self.folder.name) / 'calendar.sqlite3'),
                                        httpx.MockTransport(lambda r: httpx.Response(200, json=[])))
        self.session = 'a' * 32
        self.args = {'acao':'criar', 'data':'2030-12-25', 'titulo':'Almoço', 'hora':'12:30'}

    async def route(self, name, args, question, speaker=None, history=()):
        call = {'functionCall':{'name':name,'args':args}}
        async with connection([event([call])],None) as (api,requests,_):
            api.people, api.calendar = self.people, self.calendar
            output = [x async for x in api.stream(question, history, conversation_id=self.session, speaker=speaker)]
        return output, requests

    def text(self, output):
        return ''.join(x for x in output if isinstance(x,str))

    async def test_unknown_voice_defers_creation_then_rejects_new_name_without_registering(self):
        output,_ = await self.route('calendario',self.args,'Crie um almoço')
        self.assertEqual(self.text(output),'Quem está criando esse evento?')
        self.assertFalse(self.calendar.store.path.exists())
        output,_ = await self.route(AUTHOR_FUNCTION,{'nome':'Carlos'},'Sou Carlos')
        self.assertIn('Cadastre essa pessoa',self.text(output))
        self.assertFalse(self.calendar.store.path.exists())
        self.assertEqual([p['name'] for p in self.store.profiles()],['Deivid','Jessica'])
        self.assertEqual(self.sent,[])

    async def test_manual_author_resumes_original_request_and_schedules_exactly_one_test(self):
        await self.route('calendario',self.args,'Crie um almoço')
        # Pendência e identidade persistem após reconstruir o serviço.
        self.people = PeopleWorkflow(PeopleStore(self.store.directory,clock=lambda:self.clock[0]),self.notifications)
        output,_ = await self.route(AUTHOR_FUNCTION,{'nome':'Jessica'},'Eu sou a Jéssica')
        self.assertIn('Anotei “Almoço”',self.text(output))
        self.assertIn(self.store.get('jessica')['notifications']['topic'],self.text(output))
        self.assertIn('xis, u, pê, ó, ene, hífen, jota, é, esse, esse, i, cê, á, hífen',self.text(output))
        self.assertIn('dez minutos',self.text(output))
        panels=[x for x in output if isinstance(x,dict) and x.get('event')=='ntfy']
        self.assertEqual([x['phase'] for x in panels],['searching','done'])
        self.assertEqual(panels[-1]['data']['selected'],'jessica')
        self.assertEqual(len(self.sent),1)
        self.assertEqual(int(self.sent[0].headers['At']),2600)
        self.assertNotIn('Almoço',self.sent[0].content.decode())
        self.assertNotIn('status',self.store.get('jessica')['notifications'])
        self.assertEqual(self.store.get('jessica')['speaker_ids'],[])
        data=await self.calendar.execute({'acao':'consultar','data':'2030-12-25'})
        self.assertEqual(data['events'][0]['author_name'],'Jessica')
        self.assertNotIn('calendar_request',self.store.session(self.session))

    async def test_known_speaker_uses_profile_without_asking_and_preserves_markdown_context(self):
        path=self.store.directory/'deivid.md'
        path.write_text(path.read_text()+'Prefere respostas curtas.\n')
        output,requests=await self.route('calendario',self.args,'Crie um almoço',{'phase':'known','speaker_id':'Deivid-Souza'})
        self.assertNotIn('Quem está criando',self.text(output))
        self.assertIn('Prefere respostas curtas',str(requests[0]['systemInstruction']))
        self.assertIn('Prefere respostas curtas',path.read_text())
        self.assertEqual(path.stat().st_mode & 0o777,0o600)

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

    async def test_anonymous_or_old_voice_never_selects_profile(self):
        for speaker in ({'phase':'unknown','speaker_id':'Deivid-Souza'},
                        {'phase':'known','speaker_id':'speaker_0'}, {'phase':'error','speaker_id':''}):
            output,_=await self.route('calendario',self.args,'Crie evento',speaker)
            self.assertIn('Quem está criando',self.text(output))
        self.assertFalse(self.calendar.store.path.exists())

    async def test_event_title_or_negated_identity_cannot_claim_pending_creation(self):
        await self.route('calendario',self.args,'Crie almoço')
        for question in ('Crie o aniversário da Jessica', 'Não sou Jessica'):
            output,_=await self.route(AUTHOR_FUNCTION,{'nome':'Jessica'},question)
            self.assertIn('nome de quem está criando',self.text(output))
        self.assertFalse(self.calendar.store.path.exists())
        self.assertEqual(self.sent,[])

    async def test_similar_transcription_asks_before_creating_and_explicit_yes_resumes(self):
        await self.route('calendario',self.args,'Crie almoço')
        # Mesmo se o Gemini já tiver corrigido o argumento, a transcrição prevalece.
        output,_=await self.route(AUTHOR_FUNCTION,{'nome':'Deivid'},'Meu nome é David.')
        self.assertEqual(self.text(output),'Você é o Deivid?')
        self.assertFalse(self.calendar.store.path.exists())
        self.assertEqual(self.sent,[])
        self.people=PeopleWorkflow(PeopleStore(self.store.directory,clock=lambda:self.clock[0]),self.notifications)
        output,_=await self.route(AUTHOR_FUNCTION,{'nome':'Deivid'},'Sim.',
                                  history=[{'role':'model','text':'Você é o Deivid?'}])
        self.assertIn('Anotei',self.text(output))
        self.assertIn(self.store.get('deivid')['notifications']['topic'],self.text(output))
        data=await self.calendar.execute({'acao':'consultar','data':'2030-12-25'})
        self.assertEqual(data['events'][0]['author_name'],'Deivid')
        self.assertNotIn('author_suggestion',self.store.session(self.session))
        self.assertIsNone(self.store.by_name('David'))

    async def test_no_or_unrelated_yes_cannot_accept_similar_name(self):
        await self.route('calendario',self.args,'Crie almoço')
        output,_=await self.route(AUTHOR_FUNCTION,{'nome':'David'},'Sou David')
        self.assertEqual(self.text(output),'Você é o Deivid?')
        output,_=await self.route(AUTHOR_FUNCTION,{'nome':'Deivid'},'Não.',
                                  history=[{'role':'model','text':'Você é o Deivid?'}])
        self.assertIn('nome de quem está criando',self.text(output))
        self.assertNotIn('author_suggestion',self.store.session(self.session))
        await self.route(AUTHOR_FUNCTION,{'nome':'David'},'David')
        await self.route(AUTHOR_FUNCTION,{'nome':'Deivid'},'Sim',
                         history=[{'role':'model','text':'Quer conversar sobre outra coisa?'}])
        self.assertFalse(self.calendar.store.path.exists())
        self.assertEqual(self.sent,[])

    async def test_similar_names_with_multiple_candidates_never_pick_a_person(self):
        with self.store.lock():
            self.store.write_profile(dict(version=2,id='davide',name='Davide',speaker_ids=[],
                                          notifications=dict(topic=new_topic('davide'))),
                                     '# Davide\n\n## Contexto\n')
        await self.route('calendario',self.args,'Crie almoço')
        output,_=await self.route(AUTHOR_FUNCTION,{'nome':'David'},'Sou David')
        self.assertIn('Deivid',self.text(output))
        self.assertIn('Davide',self.text(output))
        self.assertIn('Qual deles',self.text(output))
        self.assertNotIn('author_suggestion',self.store.session(self.session))
        self.assertFalse(self.calendar.store.path.exists())

    async def test_late_current_speaker_result_is_used_but_new_session_does_not_inherit_pending(self):
        speaker={'phase':'identifying','speaker_id':''}
        async def finish():
            await asyncio.sleep(.05)
            speaker.update(phase='known',speaker_id='Deivid-Souza')
        task=asyncio.create_task(finish())
        turn=await self.people.turn(self.session,speaker,'Pedido',[])
        await task
        self.assertEqual(turn.actor['id'],'deivid')
        late={'phase':'unknown','speaker_id':''}
        turn=await self.people.turn(self.session,late,'Pedido',[])
        late.update(phase='known',speaker_id='Deivid-Souza')
        author,reply=turn.guard_calendar(self.args)
        self.assertEqual(author['id'],'deivid')
        self.assertEqual(reply,'')
        await self.route('calendario',self.args,'Crie almoço')
        self.session='b'*32
        output,_=await self.route(AUTHOR_FUNCTION,{'nome':'Deivid'},'Sou Deivid')
        self.assertIn('Não há uma criação',self.text(output))
        self.assertFalse(self.calendar.store.path.exists())

    async def test_failed_ntfy_does_not_undo_event_or_claim_test_sent(self):
        self.notifications.transport=httpx.MockTransport(lambda r:httpx.Response(503))
        output,_=await self.route('calendario',self.args,'Crie almoço',{'phase':'known','speaker_id':'Deivid-Souza'})
        self.assertIn('Anotei',self.text(output))
        self.assertIn('não consegui confirmar',self.text(output))
        self.assertNotIn('Agendei',self.text(output))
        self.assertEqual(self.calendar.store.routing_snapshot()['total'],1)
        self.assertNotIn('status',self.store.get('deivid')['notifications'])

    async def test_unknown_removal_waits_for_identity_and_similar_name_confirmation(self):
        await self.calendar.execute(self.args,author={'id':'deivid','name':'Deivid'})
        remove={'acao':'remover','data':self.args['data'],'titulo':self.args['titulo']}
        output,_=await self.route('calendario',remove,'Apague o almoço')
        self.assertEqual(self.text(output),'Quem está solicitando a remoção?')
        self.assertEqual(self.calendar.store.routing_snapshot()['total'],1)
        output,_=await self.route(AUTHOR_FUNCTION,{'nome':'Carlos'},'Sou Carlos',
                                  history=[{'role':'model','text':self.text(output)}])
        self.assertIn('Cadastre essa pessoa',self.text(output))
        output,_=await self.route(AUTHOR_FUNCTION,{'nome':'David'},'David',
                                  history=[{'role':'model','text':self.text(output)}])
        self.assertEqual(self.text(output),'Você é o Deivid?')
        self.assertEqual(self.calendar.store.routing_snapshot()['total'],1)
        output,_=await self.route(AUTHOR_FUNCTION,{'nome':'Deivid'},'Sim',
                                  history=[{'role':'model','text':'Você é o Deivid?'}])
        self.assertIn('Removi',self.text(output))
        self.assertEqual(self.calendar.store.routing_snapshot()['total'],0)
        self.assertNotIn('calendar_request',self.store.session(self.session))
        self.assertEqual(self.sent,[])

    async def test_spelled_and_repeated_name_resumes_removal_without_asking_again(self):
        for question in ('É o D-E-I-V-I-D, Deivid.', 'D E I V I D', 'Sou Deivid, Deivid.', 'Sim, sou o Deivid.'):
            with self.subTest(question=question):
                await self.calendar.execute(self.args,author={'id':'deivid','name':'Deivid'})
                await self.route('calendario',{'acao':'remover','data':self.args['data']},'Apague o almoço')
                output,_=await self.route(AUTHOR_FUNCTION,{'nome':'Deivid'},question,
                                          history=[{'role':'model','text':'Quem está solicitando a remoção?'}])
                self.assertIn('Removi',self.text(output))
                self.assertNotIn('Quem está solicitando',self.text(output))
                self.assertEqual(self.calendar.store.routing_snapshot()['total'],0)
        self.assertEqual(self.sent,[])

    async def test_natural_self_introduction_with_david_confirms_deivid_then_finishes_removal(self):
        await self.calendar.execute(dict(self.args,titulo='Evento da Jessica'),author={'id':'jessica','name':'Jessica'})
        for question in ('Eu, o David.', 'Eu o David', 'Eu, David.', 'Eu, sou o David.',
                         'Sou eu, o David.', 'Me chamo David.', 'É, o David.', 'Meu nome é, David.'):
            with self.subTest(question=question):
                created=await self.calendar.execute(self.args,author={'id':'deivid','name':'Deivid'})
                await self.route('calendario',{'acao':'remover','data':self.args['data'],'id':created['event_id']},'Remova meu almoço')
                output,requests=await self.route(AUTHOR_FUNCTION,{'nome':'Deivid'},question,
                                          history=[{'role':'model','text':'Quem está solicitando a remoção?'}])
                self.assertEqual(self.text(output),'Você é o Deivid?')
                self.assertEqual(requests,[])
                self.assertEqual(self.calendar.store.routing_snapshot()['total'],2)
                confirmation = 'Sim, eu sou o David.' if question.startswith('Eu') else 'Sim.'
                output,requests=await self.route(AUTHOR_FUNCTION,{'nome':'David'},confirmation,
                                          history=[{'role':'model','text':'Você é o Deivid?'}])
                self.assertEqual(requests,[])
                self.assertIn('Removi “Almoço”',self.text(output))
                remaining=self.calendar.store.routing_snapshot()['events']
                self.assertEqual(len(remaining),1)
                self.assertEqual(remaining[0]['author_id'],'jessica')
        self.assertEqual(self.sent,[])

    async def test_spelling_in_an_event_or_conflicting_names_does_not_identify_requester(self):
        await self.calendar.execute(self.args,author={'id':'deivid','name':'Deivid'})
        for question in ('Remova o evento do D-E-I-V-I-D, Deivid.', 'É o D-E-I-V-I-D, Jessica.',
                         'Não sou o D-E-I-V-I-D, Deivid.'):
            await self.route('calendario',{'acao':'remover','data':self.args['data']},'Apague o almoço')
            output,_=await self.route(AUTHOR_FUNCTION,{'nome':'Deivid'},question,
                                      history=[{'role':'model','text':'Quem está solicitando a remoção?'}])
            self.assertNotIn('Removi',self.text(output))
            self.assertEqual(self.calendar.store.routing_snapshot()['total'],1)

    async def test_model_asking_identity_before_saving_request_does_not_cause_second_question(self):
        await self.calendar.execute(self.args,author={'id':'deivid','name':'Deivid'})
        output,_=await self.route('calendario',{'acao':'remover','data':self.args['data']},
                                  'É o D-E-I-V-I-D, Deivid.',
                                  history=[{'role':'user','text':'Apague o almoço'}, {'role':'model','text':'Quem está falando?'}])
        self.assertIn('Removi',self.text(output))
        self.assertEqual(self.calendar.store.routing_snapshot()['total'],0)

    async def test_model_repeating_calendar_call_cannot_change_target_of_identity_confirmation(self):
        first=await self.calendar.execute(self.args,author={'id':'deivid','name':'Deivid'})
        second=await self.calendar.execute(dict(self.args,titulo='Outro'),author={'id':'deivid','name':'Deivid'})
        await self.route('calendario',{'acao':'remover','data':self.args['data'],'id':first['event_id']},'Apague o almoço')
        output,_=await self.route('calendario',{'acao':'remover_todos','escopo':'agenda'},
                                  'É o D-E-I-V-I-D, Deivid.',
                                  history=[{'role':'model','text':'Quem está solicitando a remoção?'}])
        self.assertIn('Removi “Almoço”',self.text(output))
        self.assertEqual([e['id'] for e in self.calendar.store.routing_snapshot()['events']],[second['event_id']])

    async def test_identity_after_topic_change_does_not_resume_an_old_deletion(self):
        await self.calendar.execute(self.args,author={'id':'deivid','name':'Deivid'})
        await self.route('calendario',{'acao':'remover','data':self.args['data']},'Apague o almoço')
        output,_=await self.route(AUTHOR_FUNCTION,{'nome':'Deivid'},'Sou Deivid',
                                  history=[{'role':'model','text':'Quer conversar sobre outra coisa?'}])
        self.assertIn('Não há uma criação ou remoção',self.text(output))
        self.assertEqual(self.calendar.store.routing_snapshot()['total'],1)

    async def test_person_cannot_delete_other_person_or_an_unowned_event_even_by_id(self):
        for owner,status in [({'id':'jessica','name':'Jessica'},'not_owned'),(None,'unowned')]:
            args=dict(self.args,titulo=status)
            created=await self.calendar.execute(args,author=owner)
            output,_=await self.route('calendario',{'acao':'remover','data':args['data'],'id':created['event_id']},
                                      'Remova esse evento',{'phase':'known','speaker_id':'Deivid-Souza'})
            panels=[x for x in output if isinstance(x,dict) and x.get('event')=='calendar']
            self.assertEqual(panels[-1]['data']['status'],status)
            self.assertNotIn('Removi',self.text(output))
        self.assertEqual(self.calendar.store.routing_snapshot()['total'],2)

    async def test_bulk_removal_preserves_other_people_unowned_events_and_their_reminders(self):
        for owner in ({'id':'deivid','name':'Deivid'},{'id':'jessica','name':'Jessica'},None):
            await self.calendar.execute(dict(self.args,titulo=owner['name'] if owner else 'Antigo'),author=owner)
        output,_=await self.route('calendario',{'acao':'remover_todos','escopo':'agenda'},
                                  'Apague todos',{'phase':'known','speaker_id':'Deivid-Souza'})
        remaining=self.calendar.store.routing_snapshot()['events']
        self.assertEqual({r['author_id'] for r in remaining},{'jessica',''})
        self.assertIn('outras pessoas ou sem autoria foram mantidos',self.text(output))
        with self.calendar.store.connect() as conn:
            statuses={r['author_id']:r['status'] for r in conn.execute('SELECT author_id,status FROM calendar_reminders')}
        self.assertEqual(statuses,{'deivid':'cancelled','jessica':'queued'})

    async def test_missing_identity_is_rejected_by_service_and_storage_before_deletion(self):
        await self.calendar.execute(self.args,author={'id':'deivid','name':'Deivid'})
        args={'acao':'remover_todos','escopo':'agenda'}
        with self.assertRaises(CalendarError):
            await self.calendar.execute(args)
        with self.assertRaises(CalendarError):
            self.calendar.store.apply_and_read(validate_arguments(args))
        self.assertEqual(self.calendar.store.routing_snapshot()['total'],1)

    async def test_ntfy_does_not_confirm_from_name_or_unrelated_receipt_or_generic_yes(self):
        await self.route('calendario',self.args,'Crie almoço',{'phase':'known','speaker_id':'Deivid-Souza'})
        self.clock[0]=2601
        for question,previous in [('Sou Deivid','Você é o Deivid?'),('Chegou',''),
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
        self.assertTrue(any(isinstance(x,dict) and x.get('event')=='ntfy' for x in output))
        self.clock[0]=2601
        output,_=await self.route('calendario',dict(self.args,titulo='Viagem'),'Crie viagem',speaker)
        self.assertIn('baixe o aplicativo ntfy',self.text(output))
        self.assertIn('daqui a dez minutos',self.text(output))
        self.assertEqual(len(self.sent),2)
        self.assertEqual(int(self.sent[-1].headers['At']),3201)
        self.assertNotIn('status',self.store.get('deivid')['notifications'])

    async def test_voice_can_open_settings_without_sending_or_confirming_a_test(self):
        output,_=await self.route(NOTIFICATION_FUNCTION,{'acao':'mostrar_configuracao'},'Abra a configuração do ntfy')
        panels=[x for x in output if isinstance(x,dict) and x.get('event')=='ntfy']
        self.assertEqual([x['phase'] for x in panels],['searching','done'])
        self.assertEqual(panels[-1]['data']['people'],[])
        self.assertEqual(self.sent,[])
        self.assertNotIn('status',self.store.get('deivid')['notifications'])

    async def test_settings_are_scoped_to_current_requester_not_previous_onboarding(self):
        self.store.session(self.session,lambda s:s.update(notification_person='jessica'))
        output,_=await self.route(NOTIFICATION_FUNCTION,{'acao':'mostrar_configuracao'},'Abra a configuração',
                                  {'phase':'known','speaker_id':'Deivid-Souza'})
        panels=[x for x in output if isinstance(x,dict) and x.get('event')=='ntfy']
        self.assertEqual([p['id'] for p in panels[-1]['data']['people']],['deivid'])
        output,_=await self.route(NOTIFICATION_FUNCTION,{'acao':'mostrar_configuracao'},'Abra a configuração')
        self.assertIn('De quem',self.text(output))
        self.assertTrue(all(not x['data']['people'] for x in output if isinstance(x,dict) and x.get('event')=='ntfy'))
        output,_=await self.route(NOTIFICATION_FUNCTION,{'acao':'mostrar_configuracao','nome':'Jessica'},'Jessica')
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
        self.assertEqual(self.text(output), 'Você é o Deivid?')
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
        output,_ = await self.route(NOTIFICATION_FUNCTION, {'acao':'mostrar_configuracao','nome':'Deivid'}, 'Eu, o David')
        self.assertEqual(self.text(output), 'Você é o Deivid?')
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
                                   'Sou a Jessica', {'phase':'known','speaker_id':'Deivid-Souza'})
        self.assertIn('não corresponde', self.text(output))
        self.assertTrue(all(not x['data']['people'] for x in output if isinstance(x,dict) and x.get('event')=='ntfy'))
