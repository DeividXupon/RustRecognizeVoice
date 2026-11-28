import asyncio

from people_fixtures import PeopleWorkflowFixture
from test_research_routing import connection, event
from xupon.features.calendar.service import CalendarError, validate_arguments
from xupon.features.people.profiles import PeopleStore, new_topic
from xupon.features.people.registration import Interview
from xupon.features.people.workflow import AUTHOR_FUNCTION, PeopleWorkflow


class PeopleTests(PeopleWorkflowFixture):
    async def test_claimed_name_requires_secret_before_any_calendar_write(self):
        await self.route('calendario', self.args, 'Crie um almoço')
        call = {'functionCall': {'name': AUTHOR_FUNCTION, 'args': {'nome': 'Jessica'}}}
        async with connection([event([call])], None) as (api, _, _):
            api.people, api.calendar = self.people, self.calendar
            result = [x async for x in api.stream('Sou Jessica', conversation_id=self.session)]
        challenge = next(x for x in result if isinstance(x, dict) and x['event'] == 'secret_required')
        self.assertFalse(self.calendar.store.path.exists())
        self.assertNotIn('calendar_request', self.store.session(self.session))
        interview = Interview(self.store)
        interview.challenge_for(challenge['profile_id'], challenge['call'], challenge['session'])
        speaker = {}
        self.assertIn('bloqueado', interview.answer('outra frase', speaker, self.session))
        self.assertEqual(speaker, {})
        self.assertEqual(self.sent, [])
        self.assertFalse(self.calendar.store.path.exists())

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
        self.assertEqual(panels, [])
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
        self.assertEqual(self.text(output),'Você se refere a Deivid?')
        self.assertFalse(self.calendar.store.path.exists())
        self.assertEqual(self.sent,[])
        self.people=PeopleWorkflow(PeopleStore(self.store.directory,clock=lambda:self.clock[0]),self.notifications)
        output,_=await self.route(AUTHOR_FUNCTION,{'nome':'Deivid'},'Sim.',
                                  history=[{'role':'model','text':'Você se refere a Deivid?'}])
        self.assertIn('Anotei',self.text(output))
        self.assertIn(self.store.get('deivid')['notifications']['topic'],self.text(output))
        data=await self.calendar.execute({'acao':'consultar','data':'2030-12-25'})
        self.assertEqual(data['events'][0]['author_name'],'Deivid')
        self.assertNotIn('author_suggestion',self.store.session(self.session))
        self.assertIsNone(self.store.by_name('David'))

    async def test_no_or_unrelated_yes_cannot_accept_similar_name(self):
        await self.route('calendario',self.args,'Crie almoço')
        output,_=await self.route(AUTHOR_FUNCTION,{'nome':'David'},'Sou David')
        self.assertEqual(self.text(output),'Você se refere a Deivid?')
        output,_=await self.route(AUTHOR_FUNCTION,{'nome':'Deivid'},'Não.',
                                  history=[{'role':'model','text':'Você se refere a Deivid?'}])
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
        self.assertEqual(self.text(output),'Você se refere a Deivid?')
        self.assertEqual(self.calendar.store.routing_snapshot()['total'],1)
        output,_=await self.route(AUTHOR_FUNCTION,{'nome':'Deivid'},'Sim',
                                  history=[{'role':'model','text':'Você se refere a Deivid?'}])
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
                self.assertEqual(self.text(output),'Você se refere a Deivid?')
                self.assertEqual(requests,[])
                self.assertEqual(self.calendar.store.routing_snapshot()['total'],2)
                confirmation = 'Sim, eu sou o David.' if question.startswith('Eu') else 'Sim.'
                output,requests=await self.route(AUTHOR_FUNCTION,{'nome':'David'},confirmation,
                                          history=[{'role':'model','text':'Você se refere a Deivid?'}])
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
