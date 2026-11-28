from people_fixtures import populate
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

import httpx

from xupon.adapters.notifications.ntfy.delivery import NtfyDelivery
from xupon.features.reminders.scheduler import ReminderScheduler, ZONE, reminder_times
from xupon.adapters.holidays.brasilapi.source import BrasilAPI
from xupon.features.calendar.service import CalendarService, CalendarStore, validate_arguments
from xupon.features.people.profiles import PeopleStore


def instant(value):
    return datetime.fromisoformat(value).replace(tzinfo=ZONE).timestamp()


class ReminderTimesTests(unittest.TestCase):
    def test_all_offsets_and_optional_hour_are_in_sao_paulo(self):
        rows = reminder_times('2030-01-20','15:30',instant('2030-01-01T10:00'))
        self.assertEqual([(slot,datetime.fromtimestamp(due,ZONE).isoformat()) for slot,due in rows], [
            ('day-8','2030-01-12T12:00:00-03:00'),('day-5','2030-01-15T12:00:00-03:00'),
            ('day-3','2030-01-17T12:00:00-03:00'),('day-2','2030-01-18T12:00:00-03:00'),
            ('day-1','2030-01-19T12:00:00-03:00'),('hour-3','2030-01-20T12:30:00-03:00')])
        self.assertNotIn('hour-3',dict(reminder_times('2030-01-20','',instant('2030-01-01T10:00'))))

    def test_strict_eight_five_day_thresholds_and_no_past_reminders(self):
        rows=reminder_times('2030-01-20','',instant('2030-01-12T10:00'))
        self.assertNotIn('day-8',dict(rows))
        self.assertIn('day-5',dict(rows))
        rows=reminder_times('2030-01-20','',instant('2030-01-15T10:00'))
        self.assertNotIn('day-5',dict(rows))
        rows=reminder_times('2030-01-20','15:00',instant('2030-01-19T13:00'))
        self.assertEqual([r[0] for r in rows],['hour-3'])
        self.assertEqual(reminder_times('2030-01-20','15:00',instant('2030-01-20T14:00')),[])

    def test_three_hour_notice_can_cross_midnight_and_year(self):
        rows=reminder_times('2030-01-01','01:00',instant('2029-12-31T15:00'))
        self.assertEqual(rows,[('hour-3',int(instant('2029-12-31T22:00')))])


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder=tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.clock=[instant('2030-01-01T10:00')]
        self.store=CalendarStore(Path(self.folder.name)/'calendar.sqlite3',lambda:self.clock[0])
        self.people=populate(PeopleStore(Path(self.folder.name)/'people',lambda:self.clock[0]))
        self.service=CalendarService(self.store,BrasilAPI(httpx.MockTransport(lambda r:httpx.Response(200,json=[]))))
        self.author={'id':'deivid','name':'Deivid'}
        self.calls=[]
        self.fail=False
        def request(method,url,**kwargs):
            self.calls.append((method,url,kwargs))
            return SimpleNamespace(status_code=503 if self.fail else 200,
                                   json=lambda: {'id':'remote-id','topic':url.split('/')[-2],'time':int(kwargs['headers']['At'])})
        self.scheduler=ReminderScheduler(self.store,self.people,NtfyDelivery(request),lambda:self.clock[0])

    async def create(self):
        return await self.service.execute(dict(acao='criar',data='2030-01-10',titulo='Consulta',hora='15:00'),author=self.author)

    def confirm(self):
        self.people.update_notifications('deivid',lambda s:s.update(status='confirmed'))

    def reminders(self):
        with self.store.connect() as conn:
            return [dict(r) for r in conn.execute('SELECT * FROM calendar_reminders ORDER BY due_at')]

    async def test_persisted_schedule_waits_for_confirmed_profile_and_is_idempotent(self):
        await self.create()
        self.assertEqual(len(self.reminders()),6)
        await self.create()
        self.assertEqual(len(self.reminders()),6)
        self.scheduler.tick()
        self.assertEqual(self.calls,[])
        self.confirm()
        self.scheduler.tick()
        self.assertEqual(len(self.calls),1)
        self.assertIn('/'+self.people.get('deivid')['notifications']['topic']+'/xupon-',self.calls[0][1])
        self.assertEqual(self.reminders()[0]['status'],'scheduled')
        self.scheduler.tick()
        self.assertEqual(len(self.calls),1)
        self.clock[0]=instant('2030-01-02T13:00')
        self.scheduler.tick()
        self.assertEqual(len(self.calls),2)
        self.assertEqual(self.reminders()[0]['status'],'elapsed')

    async def test_deleting_event_cancels_remote_schedule_and_all_local_future_jobs(self):
        await self.create()
        self.confirm()
        self.scheduler.tick()
        result=await self.service.execute(dict(acao='remover_todos',escopo='agenda',data='2030-01-10'),author=self.author)
        self.assertEqual(result['removed_count'],1)
        self.scheduler.tick()
        self.assertEqual([c[0] for c in self.calls],['POST','DELETE'])
        self.assertEqual(self.calls[0][1],self.calls[1][1])
        self.assertTrue(all(r['status']=='cancelled' for r in self.reminders()))

    async def test_network_failure_retries_same_sequence_without_losing_persistent_job(self):
        await self.create()
        self.confirm()
        self.fail=True
        self.scheduler.tick()
        first=self.calls[0][1]
        self.assertEqual(self.reminders()[0]['status'],'sending')
        self.clock[0]+=16
        self.fail=False
        restarted=ReminderScheduler(CalendarStore(self.store.path),self.people,self.scheduler.delivery,lambda:self.clock[0])
        restarted.tick()
        self.assertEqual(self.calls[-1][1],first)
        self.assertEqual(self.reminders()[0]['status'],'scheduled')

    async def test_deletion_during_publish_is_not_overwritten_by_success_response(self):
        await self.create()
        self.confirm()
        original=self.scheduler.delivery.request
        def remove_while_sending(method,url,**kwargs):
            if method == 'POST':
                self.store.apply_and_read(validate_arguments(dict(acao='remover_todos',escopo='agenda',data='2030-01-10')),author=self.author)
            return original(method,url,**kwargs)
        self.scheduler.delivery.request=remove_while_sending
        self.scheduler.tick()
        self.assertEqual(self.reminders()[0]['status'],'cancel_pending')
        self.scheduler.tick()
        self.assertEqual([c[0] for c in self.calls],['POST','DELETE'])
        self.assertTrue(all(r['status']=='cancelled' for r in self.reminders()))

    async def test_missed_times_are_not_sent_in_a_burst_after_restart(self):
        await self.create()
        self.confirm()
        self.clock[0]=instant('2030-01-11T12:00')
        self.scheduler.tick()
        self.assertEqual(self.calls,[])
        self.assertTrue(all(r['status']=='missed' for r in self.reminders()))

    async def test_old_unowned_events_are_not_assigned_to_someone_automatically(self):
        await self.service.execute(dict(acao='criar',data='2030-01-10',titulo='Antigo'))
        self.confirm()
        self.scheduler.tick()
        self.assertEqual(self.reminders(),[])
        self.assertEqual(self.calls,[])
