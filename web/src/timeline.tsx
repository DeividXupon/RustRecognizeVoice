import { useState, type FormEvent } from 'react'
import { ArrowLeft, ArrowUpRight, RefreshCw, SlidersHorizontal } from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from './ui/card'
import { Button } from './ui/button'
import { Input } from './ui/input'
import { label, timestamp, type ActivityData, type Labels, type TurnDetails } from './api'
import { Citations, Logs, Pages, QueryState, RecordsTable, Status, TimeValue, turnLink, useQuery } from './observe'

const kinds = ['run', 'turn', 'log', 'provider', 'tool', 'wake', 'device', 'settings']
type Filters = { days: string; kind: string; component: string; status: string }
const initial = { days: '7', kind: '', component: '', status: '' }

export function Timeline({ t, zone }: { t: Labels; zone?: string }) {
  const [filters, setFilters] = useState<Filters>(initial)
  const [search, setSearch] = useState<Filters>(initial)
  const [pages, setPages] = useState<string[]>([''])
  const cursor = pages.at(-1) ?? ''
  const params = new URLSearchParams({ ...filters, cursor })
  const { data, error, refresh } = useQuery<ActivityData>('activity?' + params, cursor ? 0 : 8000)
  function submit(event: FormEvent) {
    event.preventDefault()
    setPages([''])
    setFilters({ ...search, component: search.component.trim().toLowerCase(), status: search.status.trim().toLowerCase() })
  }
  return (
    <div className="stack">
      <Card>
        <CardHeader>
          <CardTitle>{t.timeline}</CardTitle>
          <CardDescription>{t.timelineDescription}</CardDescription>
        </CardHeader>
        <CardContent>
          <form className="activity-filters" onSubmit={submit}>
            <label>{t.period}<select value={search.days} onChange={(e) => setSearch({ ...search, days: e.target.value })}>
              <option value="1">{t.lastDay}</option><option value="7">{t.lastWeek}</option><option value="30">{t.lastMonth}</option>
            </select></label>
            <label>{t.category}<select value={search.kind} onChange={(e) => setSearch({ ...search, kind: e.target.value })}>
              <option value="">{t.all}</option>
              {kinds.map((kind) => <option key={kind} value={kind}>{label(t, kind)}</option>)}
            </select></label>
            <label>{t.component}<Input maxLength={80} value={search.component} onChange={(e) => setSearch({ ...search, component: e.target.value })} /></label>
            <label>{t.result}<select value={search.status} onChange={(e) => setSearch({ ...search, status: e.target.value })}>
              <option value="">{t.all}</option>
              {['done', 'error', 'warning', 'failed', 'interrupted', 'cancelled', 'uncertain', 'ready', 'lost', 'recovered', 'recognized', 'no_speech', 'pending', 'applied'].map((status) => (
                <option key={status} value={status}>{label(t, status)}</option>
              ))}
            </select></label>
            <Button size="sm"><SlidersHorizontal size={15} /> {t.filter}</Button>
            <Button variant="outline" size="icon" type="button" aria-label={t.refresh} onClick={refresh}><RefreshCw size={15} /></Button>
          </form>
        </CardContent>
        {!data ? <QueryState error={error} refresh={refresh} t={t} /> : data.items.length === 0 ? (
          <CardContent><p className="empty">{t.noActivity}</p></CardContent>
        ) : (
          <>
            <RecordsTable columns={[t.when, t.category, t.component, t.result, t.elapsed, t.details]}>
              {data.items.map((item) => (
                <tr key={item.kind + item.id}>
                  <td className="number">{timestamp(item.at, zone)}</td>
                  <td>{label(t, item.kind)}</td>
                  <td><strong>{label(t, item.component)}</strong>{item.detail && <small>{label(t, item.detail)}</small>}</td>
                  <td><Status value={item.status} t={t} /></td>
                  <td><TimeValue ms={item.duration_ms} /></td>
                  <td>{item.turn_id && <a className="record-link" href={turnLink(item.turn_id)}>{t.openTurn} <ArrowUpRight size={14} /></a>}</td>
                </tr>
              ))}
            </RecordsTable>
            <Pages previous={cursor ? () => setPages(pages.slice(0, -1)) : undefined}
              next={data.next_cursor ? () => setPages([...pages, data.next_cursor!]) : undefined} t={t} />
          </>
        )}
      </Card>
    </div>
  )
}

export function TurnView({ id, t, zone }: { id: string; t: Labels; zone?: string }) {
  const { data, error, refresh } = useQuery<TurnDetails>('turns/' + encodeURIComponent(id), 5000)
  if (!data) return (
    <div className="stack"><a className="record-link" href="#timeline"><ArrowLeft size={15} /> {t.timeline}</a><QueryState error={error} refresh={refresh} t={t} /></div>
  )
  const marks = Object.entries(data.turn.marks_ms).sort((a, b) => a[1] - b[1])
  const maximum = Math.max(1, ...marks.map(([, value]) => value))
  return (
    <div className="stack">
      <a className="record-link" href="#timeline"><ArrowLeft size={15} /> {t.timeline}</a>
      <Card>
        <CardHeader><CardTitle>{t.turnNumber} {data.turn.worker_turn_id}</CardTitle>
          <CardDescription>{timestamp(data.turn.started_at, zone)} · {label(t, data.turn.trigger)}</CardDescription>
        </CardHeader>
        <CardContent className="turn-summary">
          <Status value={data.turn.outcome} t={t} />
          <span>{t.latency} <strong><TimeValue ms={data.turn.response_latency_ms} /></strong></span>
          {data.wake.map((wake) => <span key={wake.detector}>
            {t.detector} <strong>{wake.detector}</strong> · {t.score} {wake.score?.toFixed(6) ?? t.none} · {t.threshold} {wake.threshold?.toFixed(6) ?? t.none}
          </span>)}
        </CardContent>
        {marks.length > 0 && <CardContent><ol className="stages">
          {marks.map(([name, value]) => <li key={name}><span>{label(t, name)}</span>
            <progress max={maximum} value={value} aria-label={label(t, name)} />
            <TimeValue ms={value} />
          </li>)}
        </ol></CardContent>}
      </Card>
      {data.tools.length > 0 && <Card>
        <CardHeader><CardTitle>{t.toolsTitle}</CardTitle></CardHeader>
        <RecordsTable columns={[t.toolName, t.result, t.elapsed]}>
          {data.tools.map((tool) => <tr key={tool.id}><td>
            <strong>{label(t, tool.tool)}</strong>
            {tool.error_code && <small>{label(t, tool.error_code)}</small>}
          </td><td><Status t={t} value={tool.outcome} /></td><td><TimeValue ms={tool.duration_ms} /></td></tr>)}
        </RecordsTable>
      </Card>}
      {data.providers.length > 0 && <Card>
        <CardHeader><CardTitle>{t.providersTitle}</CardTitle></CardHeader>
        <RecordsTable columns={[t.service, t.category, t.result, t.elapsed, t.usage]}>
          {data.providers.map((call) => <tr key={call.id}><td><strong>{call.provider}</strong><small>{call.model}</small></td>
            <td>{label(t, call.capability)}</td><td><Status t={t} value={call.outcome} />{call.error_code && <small>{call.error_code}</small>}</td>
            <td><TimeValue ms={call.duration_ms} /></td>
            <td>{call.usage ? Object.entries(call.usage).map(([key, count]) => <small key={key}>{label(t, key)} {count}</small>) : t.none}</td>
          </tr>)}
        </RecordsTable>
      </Card>}
      {data.sources.length > 0 && <Card><CardContent><Citations sources={data.sources} t={t} /></CardContent></Card>}
      {data.logs.length > 0 && <Card><CardHeader><CardTitle>{t.diagnostics}</CardTitle></CardHeader>
        <CardContent><Logs logs={data.logs} zone={zone} t={t} /></CardContent></Card>}
    </div>
  )
}
