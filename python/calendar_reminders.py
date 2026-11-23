"""Outbox persistente: datas locais, entrega futura no ntfy e cancelamento por evento."""

from datetime import datetime, time as wall_time, timedelta
import hashlib
import threading
import time
from zoneinfo import ZoneInfo

import requests

ZONE = ZoneInfo('America/Sao_Paulo')
SERVER = 'https://ntfy.sh'
WINDOW = 3 * 86400 - 60


def reminder_times(day, hour, created_at):
    event_day = datetime.strptime(day, '%Y-%m-%d').date()
    created = datetime.fromtimestamp(created_at, ZONE)
    days = (event_day - created.date()).days
    result = []
    for offset in (8, 5, 3, 2, 1):
        if offset in (8, 5) and days <= offset:
            continue
        due = datetime.combine(event_day - timedelta(days=offset), wall_time(12), ZONE).timestamp()
        if due > created_at:
            result.append((f'day-{offset}', int(due)))
    if hour:
        event_time = datetime.combine(event_day, wall_time.fromisoformat(hour), ZONE)
        due = (event_time - timedelta(hours=3)).timestamp()
        if due > created_at:
            result.append(('hour-3', int(due)))
    return result


def prepare_schema(connection):
    connection.execute('''CREATE TABLE IF NOT EXISTS calendar_reminders (
        sequence TEXT PRIMARY KEY, event_id TEXT NOT NULL, author_id TEXT NOT NULL,
        title TEXT NOT NULL, date TEXT NOT NULL, time TEXT NOT NULL,
        slot TEXT NOT NULL, due_at INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'queued', topic TEXT NOT NULL DEFAULT '',
        attempts INTEGER NOT NULL DEFAULT 0, next_attempt REAL NOT NULL DEFAULT 0,
        UNIQUE(event_id, slot))''')
    connection.execute('CREATE INDEX IF NOT EXISTS reminders_due ON calendar_reminders(status, due_at)')


def enqueue(connection, event_id, item, author, created_at):
    if not author:
        return
    for slot, due in reminder_times(item['data'], item['hora'], created_at):
        sequence = 'xupon-' + hashlib.sha256(f'{event_id}:{slot}'.encode()).hexdigest()[:32]
        connection.execute('''INSERT OR IGNORE INTO calendar_reminders
            (sequence,event_id,author_id,title,date,time,slot,due_at)
            VALUES (?,?,?,?,?,?,?,?)''',
            (sequence,event_id,author['id'],item['titulo'],item['data'],item['hora'],slot,due))


def cancel_removed(connection):
    connection.execute('''UPDATE calendar_reminders SET
        status=CASE WHEN status IN ('scheduled','sending','cancel_pending') THEN 'cancel_pending' ELSE 'cancelled' END,
        next_attempt=0 WHERE event_id NOT IN (SELECT id FROM events)
        AND status IN ('queued','sending','scheduled','cancel_pending')''')


class ReminderScheduler:
    def __init__(self, store, people, request=None, clock=time.time):
        self.store, self.people, self.clock = store, people, clock
        self.request = request or requests.request

    def tick(self):
        now = self.clock()
        failures = 0
        profiles = {p['id']: p for p in self.people.profiles()}
        with self.store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            cancel_removed(conn)
            conn.execute("UPDATE calendar_reminders SET status='elapsed' WHERE status='scheduled' AND due_at<=?", (now,))
            # Uma entrega cujo horário passou enquanto o agente estava desligado
            # não reaparece como uma rajada de lembretes antigos ao ligar.
            conn.execute("UPDATE calendar_reminders SET status='missed' WHERE status IN ('queued','sending') AND due_at<=?", (now,))
            rows = [dict(r) for r in conn.execute('''SELECT * FROM calendar_reminders
                WHERE next_attempt<=? AND (status='cancel_pending' OR
                (status IN ('queued','sending') AND due_at<=?)) ORDER BY due_at LIMIT 100''', (now, now + WINDOW))]
            conn.commit()
        for row in rows:
            cancelling = row['status'] == 'cancel_pending'
            profile = profiles.get(row['author_id'])
            if not cancelling and (not profile or profile['notifications'].get('status') != 'confirmed'):
                continue
            topic = row['topic'] if cancelling else profile['notifications']['topic']
            if not topic:
                continue
            # Claim curto no banco; nunca segura uma transação durante a rede.
            with self.store.connect() as conn:
                cursor = conn.execute('''UPDATE calendar_reminders SET status=?,topic=?,next_attempt=?
                    WHERE sequence=? AND status=? AND next_attempt<=?''',
                    ('cancel_pending' if cancelling else 'sending', topic, now + 30,
                     row['sequence'], row['status'], now))
                conn.commit()
                if cursor.rowcount != 1:
                    continue
            try:
                url = f'{SERVER}/{topic}/{row["sequence"]}'
                if cancelling:
                    response = self.request('DELETE', url, timeout=(3, 7), allow_redirects=False)
                    if response.status_code not in (200, 404):
                        raise ValueError()
                else:
                    date = datetime.strptime(row['date'], '%Y-%m-%d').strftime('%d/%m/%Y')
                    when = f'{date} às {row["time"]}' if row['time'] else f'{date}, dia inteiro'
                    body = f'Lembrete do Xupon: {row["title"]}. Evento em {when}.'
                    headers = {'Title': 'Xupon - lembrete', 'Content-Type': 'text/plain; charset=utf-8'}
                    if row['due_at'] - self.clock() >= 10:
                        headers['At'] = str(row['due_at'])
                    elif row['due_at'] < self.clock():
                        with self.store.connect() as conn:
                            conn.execute("UPDATE calendar_reminders SET status='missed' WHERE sequence=? AND status='sending'", (row['sequence'],))
                            conn.commit()
                        continue
                    response = self.request('POST', url, data=body.encode('utf-8'), headers=headers,
                                            timeout=(3, 7), allow_redirects=False)
                    if response.status_code != 200:
                        raise ValueError()
                    data = response.json()
                    if (not isinstance(data, dict) or data.get('topic') != topic
                            or not isinstance(data.get('id'), str) or not data['id']
                            or type(data.get('time')) is not int or abs(data['time'] - row['due_at']) > 10):
                        raise ValueError()
                with self.store.connect() as conn:
                    conn.execute('''UPDATE calendar_reminders SET status=?, next_attempt=0
                        WHERE sequence=? AND status=?''',
                        ('cancelled' if cancelling else 'scheduled', row['sequence'], 'cancel_pending' if cancelling else 'sending'))
                    conn.commit()
            except (requests.RequestException, ValueError, TypeError):
                failures += 1
                with self.store.connect() as conn:
                    conn.execute('''UPDATE calendar_reminders SET attempts=attempts+1,next_attempt=?
                        WHERE sequence=?''', (self.clock() + min(300, 15 * 2 ** min(row['attempts'], 5)), row['sequence']))
                    conn.commit()
        return failures


class ReminderWorker:
    def __init__(self, emit, scheduler=None):
        from calendar_service import CalendarStore
        from people import PeopleStore
        self.scheduler = scheduler or ReminderScheduler(CalendarStore(), PeopleStore())
        self.emit, self.stopped = emit, threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name='calendar-reminders')
        self.thread.start()

    def _run(self):
        warned = False
        while not self.stopped.is_set():
            try:
                failed = self.scheduler.tick()
                if failed and not warned:
                    self.emit('notice', message='O ntfy não confirmou um agendamento ou cancelamento; vou tentar novamente.', error=False)
                warned = bool(failed)
            except Exception:
                if not warned:
                    self.emit('notice', message='Não consegui atualizar os lembretes; os pedidos pendentes permanecem salvos.', error=False)
                    warned = True
            self.stopped.wait(15)

    def close(self):
        self.stopped.set()
        self.thread.join(timeout=.2)
