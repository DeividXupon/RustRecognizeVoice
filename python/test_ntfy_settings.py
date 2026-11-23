from pathlib import Path
import tempfile
import unittest

import httpx

from ntfy_onboarding import NtfyOnboarding
from ntfy_settings import NtfySettings
from people import PeopleError, PeopleStore


class SettingsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.clock = [2000.0]
        self.store = PeopleStore(Path(self.folder.name), clock=lambda:self.clock[0])
        self.sent = []
        def publish(request):
            self.sent.append(request)
            return httpx.Response(200, json={'id':'test-id', 'topic':request.url.path.strip('/'),
                                            'time':int(request.headers['At'])})
        self.notifications = NtfyOnboarding(self.store,httpx.MockTransport(publish),lambda:self.clock[0])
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
        self.notifications.transport=httpx.MockTransport(lambda r:httpx.Response(503))
        data,message=await self.settings.execute('test','deivid')
        self.assertEqual(data['people'][0]['status'],'not_configured')
        self.assertEqual(data['people'][0]['test_status'],'uncertain')
        self.assertIn('não consegui confirmar',message)
        self.assertNotIn('evento está salvo',message)
        self.assertFalse(data['people'][0]['can_confirm'])
