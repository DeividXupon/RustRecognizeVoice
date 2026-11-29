import { useState } from 'react'
import { CalendarDays, Clock3, UserRound } from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from './ui/card'
import { Input } from './ui/input'
import { label, timestamp, type AgendaData, type ConversationData, type Labels, type PageResult, type Person, type Reminder, type Snapshot } from './api'
import { Citations, Pages, QueryState, Status, turnLink, useQuery } from './observe'

const limit = 25
type Props = { t: Labels; zone?: string }

export function ConversationView({ live, t, zone }: Props & { live: Snapshot }) {
  const [offset, setOffset] = useState(0)
  const { data, error, refresh } = useQuery<ConversationData>('conversation?limit=' + limit + '&offset=' + offset, 2000)
  const visible = data?.session && data.session.expires_at > Date.now() / 1000
  const turns = visible ? [...data.items].reverse() : []
  const useLive = offset === 0 && (!data?.session || live.session_id === data.session.id)
  const incoming = useLive ? live.turns.at(-1) : undefined
  const latest = turns.at(-1)
  const ongoing = incoming?.user && latest?.question === incoming.user && !latest.answer ? incoming.assistant : ''
  const extra = incoming && (!latest || latest.question !== incoming.user) ? incoming : undefined

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t.conversation}</CardTitle>
        {visible && <CardDescription>{t.expires} {timestamp(data.session!.expires_at, zone)}</CardDescription>}
      </CardHeader>
      <CardContent>
        {!data && !extra ? <QueryState error={error} refresh={refresh} t={t} /> : (
          turns.length > 0 || extra ? <div className="thread">
            {turns.map((item) => (
              <div className="turn" key={item.id}>
                <Message title={t.you} text={item.question} />
                <Message title="Xupon" text={item.answer || (item.id === latest?.id ? ongoing : '')} assistant />
                <div className="message-meta">
                  {item.interrupted ? <Status t={t} value="interrupted" /> : null}
                  {item.metrics_id && <a className="record-link" href={turnLink(item.metrics_id)}>{t.openTurn}</a>}
                </div>
                <Citations sources={item.sources} t={t} />
              </div>
            ))}
            {extra && <div className="turn">
              <Message title={t.you} text={extra.user} />
              <Message title="Xupon" text={extra.assistant} assistant />
            </div>}
          </div> : <p className="empty">{t.empty}</p>
        )}
      </CardContent>
      <Pages previous={offset > 0 ? () => setOffset(Math.max(0, offset - limit)) : undefined}
        next={visible && data.next_offset !== null ? () => setOffset(data.next_offset!) : undefined} t={t} />
    </Card>
  )
}

function Message({ title, text, assistant }: { title: string; text: string; assistant?: boolean }) {
  return text && <div className={'message' + (assistant ? ' assistant' : '')}><strong>{title}</strong><p>{text}</p></div>
}

function Reminders({ reminders, t, zone }: Props & { reminders: Reminder[] }) {
  return (
    <ul className="record-list reminder-list">
      {reminders.map((job) => <li key={job.sequence}>
        <div>{job.title && <strong>{job.title}</strong>}<p>{timestamp(job.due_at, zone)}</p>
          <small>{t.attempts} {job.attempts}{job.next_attempt > 0 && ' · ' + t.nextAttempt + ' ' + timestamp(job.next_attempt, zone)}</small>
        </div>
        <Status value={job.status} t={t} />
      </li>)}
    </ul>
  )
}

export function Agenda({ t, zone }: Props) {
  const [month, setMonth] = useState('')
  const [offset, setOffset] = useState(0)
  const query = new URLSearchParams({ month, offset: String(offset), limit: String(limit) })
  const { data, refresh, error } = useQuery<AgendaData>('agenda?' + query, 12000)
  return (
    <div className="stack">
      <Card>
        <CardHeader><CardTitle>{t.calendarEvents}</CardTitle></CardHeader>
        <CardContent>
          <label className="month-filter"><CalendarDays size={16} />{t.month}
            <Input type="month" value={month || data?.month || ''} onChange={(event) => {
              setMonth(event.target.value)
              setOffset(0)
            }} />
          </label>
        </CardContent>
        {!data ? <QueryState error={error} refresh={refresh} t={t} /> : <CardContent>
          {data.items.length === 0 && <p className="empty">{t.noEvents}</p>}
          {data.items.map((item) => <details className="household-row" key={item.id}>
            <summary>
              <div><strong>{item.title}</strong><small>{item.date} · {item.time || t.allDay}{item.author_name ? ' · ' + item.author_name : ''}</small></div>
              <span>{t.reminders} {item.reminders.length}</span>
            </summary>
            {item.description && <p className="prose-text">{item.description}</p>}
            {item.reminders.length > 0 && <Reminders reminders={item.reminders} t={t} zone={item.timezone} />}
          </details>)}
        </CardContent>}
        <Pages previous={offset > 0 ? () => setOffset(Math.max(0, offset - limit)) : undefined}
          next={data?.next_offset != null ? () => setOffset(data.next_offset!) : undefined} t={t} />
      </Card>
      {data && data.cancelled.length > 0 && <Card>
        <CardHeader><CardTitle>{t.removedEventReminders}</CardTitle></CardHeader>
        <CardContent><Reminders reminders={data.cancelled} t={t} zone={zone} /></CardContent>
      </Card>}
    </div>
  )
}

export function People({ t, zone }: Props) {
  const [offset, setOffset] = useState(0)
  const { data, error, refresh } = useQuery<PageResult<Person>>('people?limit=' + limit + '&offset=' + offset, 12000)
  return (
    <Card>
      <CardHeader><CardTitle>{t.householdProfiles}</CardTitle></CardHeader>
      {!data ? <QueryState error={error} refresh={refresh} t={t} /> : <CardContent>
        {data.items.length === 0 && <p className="empty">{t.noPeople}</p>}
        {data.items.map((person) => <details className="household-row" key={person.id}>
          <summary><div className="person-label"><span className="avatar"><UserRound size={17} /></span>
            <div><strong>{person.name}</strong><small>{t.voiceEnrollments} {person.voices} · {t.recordings} {person.recordings}</small></div>
          </div><Status value={person.notification_status} t={t} /></summary>
          {person.context && <p className="prose-text">{person.context}</p>}
          <ul className="record-list">
            <li><div><strong>{t.notificationSubscription}</strong>
              {person.confirmed_at && <p>{timestamp(person.confirmed_at, zone)} {person.confirmation_source && ' · ' + label(t, person.confirmation_source)}</p>}
            </div><Status value={person.notification_status} t={t} /></li>
            {person.test_status && <li><div><strong>{t.notificationTest}</strong>
              {person.scheduled_for && <p><Clock3 size={14} /> {timestamp(person.scheduled_for, zone)}</p>}
            </div><Status value={person.test_status} t={t} /></li>}
          </ul>
        </details>)}
      </CardContent>}
      <Pages previous={offset > 0 ? () => setOffset(Math.max(0, offset - limit)) : undefined}
        next={data?.next_offset != null ? () => setOffset(data.next_offset!) : undefined} t={t} />
    </Card>
  )
}
