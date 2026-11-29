import { useState } from 'react'
import { ArrowUpRight } from 'lucide-react'
import { timestamp, type Labels, type PageResult, type Session } from './api'
import { Pages, QueryState, useQuery } from './observe'
import { Card, CardContent } from './ui/card'

const limit = 25

export function Sessions({ t, zone }: { t: Labels; zone?: string }) {
  const [offset, setOffset] = useState(0)
  const { data, error, refresh } = useQuery<PageResult<Session>>(
    'sessions?limit=' + limit + '&offset=' + offset, offset === 0 ? 5000 : 0,
  )
  return (
    <Card>
      {!data ? <QueryState error={error} refresh={refresh} t={t} /> : (
        <CardContent>
          {data.items.length === 0 && <p className="empty">{t.noSessions}</p>}
          {data.items.map((session) => (
            <details className="household-row session-row" key={session.id} open={session.active}>
              <summary>
                <div>
                  <strong>{timestamp(session.started_at, zone)}</strong>
                  <small>{t.turns} {session.turn_count}</small>
                </div>
                <span className={'status-pill ' + (session.active ? 'success' : 'neutral')}>
                  {session.active ? t.sessionActive : t.sessionEnded}
                </span>
              </summary>
              <p className="session-date">
                {session.active ? t.expires : t.sessionEndedAt} {timestamp(session.ended_at ?? session.expires_at, zone)}
              </p>
              <h2>{t.sessionSummary}</h2>
              {session.summary ? (
                <ul className="session-topics">
                  {session.summary.split('\n').map((line, index) => (
                    <li key={index}>{line.replace(/^- /, '')}</li>
                  ))}
                </ul>
              ) : <p className="prose-text">{t.noSessionSummary}</p>}
              {session.active && (
                <a className="record-link" href="#conversation">{t.conversation} <ArrowUpRight size={14} /></a>
              )}
            </details>
          ))}
        </CardContent>
      )}
      <Pages previous={offset > 0 ? () => setOffset(Math.max(0, offset - limit)) : undefined}
        next={data?.next_offset != null ? () => setOffset(data.next_offset!) : undefined} t={t} />
    </Card>
  )
}
