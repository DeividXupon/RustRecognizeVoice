import { useState, type FormEvent } from 'react'
import * as Tooltip from '@radix-ui/react-tooltip'
import { ArrowLeft, ArrowUpRight, RefreshCw, SlidersHorizontal } from 'lucide-react'
import { Card, CardContent, CardHeader, CardTitle } from './ui/card'
import { Button } from './ui/button'
import { Input } from './ui/input'
import { SelectField } from './ui/select'
import { label, timestamp, type ActivityData, type Labels, type TurnDetails } from './api'
import { Citations, Logs, Pages, QueryState, RecordsTable, Status, TimeValue, turnLink, useQuery } from './observe'

import { ProviderCalls } from './provider-calls'
import { TurnPerformance } from './turn-performance'

const kinds = ['run', 'turn', 'log', 'provider', 'tool', 'wake', 'device', 'settings']
type Filters = { days: string; kind: string; component: string; status: string }
const initial = { days: '7', kind: '', component: '', status: '' }

function ActivityLabel({ value, hintKey = value, t }: { value: string; hintKey?: string; t: Labels }) {
  const text = label(t, value)
  const hints: Readonly<Record<string, string>> = t.activityHints
  const hint = Object.hasOwn(hints, hintKey) ? hints[hintKey] : undefined
  if (!hint) return text
  return (
    <Tooltip.Root>
      <Tooltip.Trigger asChild><button type="button" className="activity-hint">{text}</button></Tooltip.Trigger>
      <Tooltip.Portal>
        <Tooltip.Content className="activity-tooltip" sideOffset={6} collisionPadding={12}>{hint}</Tooltip.Content>
      </Tooltip.Portal>
    </Tooltip.Root>
  )
}

export function Timeline({ t, zone }: { t: Labels; zone?: string }) {
  const [filters, setFilters] = useState<Filters>(initial)
  const [search, setSearch] = useState<Filters>(initial)
  const [hideGenericLogs, setHideGenericLogs] = useState(false)
  const [pages, setPages] = useState<string[]>([''])
  const cursor = pages.at(-1) ?? ''
  const params = new URLSearchParams({ ...filters, cursor })
  if (hideGenericLogs) params.set('hide_generic_logs', '1')
  const { data, error, refresh } = useQuery<ActivityData>('activity?' + params, cursor ? 0 : 8000)
  function submit(event: FormEvent) {
    event.preventDefault()
    setPages([''])
    setFilters({ ...search, component: search.component.trim().toLowerCase(), status: search.status.trim().toLowerCase() })
  }
  return (
    <div className="stack">
      <Card>
        <CardContent>
          <form className="activity-filters" onSubmit={submit}>
            <label>{t.period}<SelectField label={t.period} value={search.days} onChange={(days) => setSearch({ ...search, days })}
              options={[{ value: '1', label: t.lastDay }, { value: '7', label: t.lastWeek }, { value: '30', label: t.lastMonth }]} /></label>
            <label>{t.category}<SelectField label={t.category} value={search.kind} onChange={(kind) => setSearch({ ...search, kind })}
              options={[{ value: '', label: t.all }, ...kinds.map((value) => ({ value, label: label(t, value) }))]} /></label>
            <label>{t.component}<Input maxLength={80} value={search.component} onChange={(e) => setSearch({ ...search, component: e.target.value })} /></label>
            <label>{t.result}<SelectField label={t.result} value={search.status} onChange={(status) => setSearch({ ...search, status })}
              options={[{ value: '', label: t.all }, ...['done', 'error', 'warning', 'failed', 'interrupted', 'cancelled', 'uncertain', 'ready', 'lost', 'recovered', 'recognized', 'no_speech', 'pending', 'applied']
                .map((value) => ({ value, label: label(t, value) }))]} /></label>
            <Button size="sm"><SlidersHorizontal size={15} /> {t.filter}</Button>
            <Button variant="outline" size="icon" type="button" aria-label={t.refresh} onClick={refresh}><RefreshCw size={15} /></Button>
            <button className="activity-switch" type="button" role="switch" aria-checked={hideGenericLogs} onClick={() => {
              setPages([''])
              setHideGenericLogs((hidden) => !hidden)
            }}>
              <span className="activity-switch-track" aria-hidden="true" />{t.hideGenericLogs}
            </button>
          </form>
        </CardContent>
        {!data ? <QueryState error={error} refresh={refresh} t={t} /> : data.items.length === 0 ? (
          <CardContent><p className="empty">{t.noActivity}</p></CardContent>
        ) : (
          <>
            <Tooltip.Provider delayDuration={300}>
              <RecordsTable columns={[t.when, t.category, t.component, t.result, t.elapsed, t.details]}>
                {data.items.map((item) => (
                  <tr key={item.kind + item.id}>
                    <td className="number">{timestamp(item.at, zone)}</td>
                    <td>{label(t, item.kind)}</td>
                    <td>
                      <strong>
                        <ActivityLabel value={item.component} t={t}
                          hintKey={item.kind === 'wake' && item.component.toLowerCase().endsWith('.onnx') ? 'wakeModel' : item.component} />
                      </strong>
                      {item.detail && <small><ActivityLabel value={item.detail} t={t} /></small>}
                    </td>
                    <td><Status value={item.status} t={t} /></td>
                    <td><TimeValue ms={item.duration_ms} /></td>
                    <td>{item.turn_id && <a className="record-link" href={turnLink(item.turn_id)}>{t.openTurn} <ArrowUpRight size={14} /></a>}</td>
                  </tr>
                ))}
              </RecordsTable>
            </Tooltip.Provider>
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
  return (
    <div className="stack turn-details">
      <a className="record-link" href="#timeline"><ArrowLeft size={15} /> {t.timeline}</a>
      <TurnPerformance key={id} data={data} t={t} zone={zone} />
      {data.tools.length > 0 && <Card>
        <CardHeader><CardTitle>{t.toolsTitle}</CardTitle></CardHeader>
        <RecordsTable columns={[t.toolName, t.result, t.elapsed]}>
          {data.tools.map((tool) => <tr key={tool.id}><td>
            <strong>{label(t, tool.tool)}</strong>
            {tool.error_code && <small>{label(t, tool.error_code)}</small>}
          </td><td><Status t={t} value={tool.outcome} /></td><td><TimeValue ms={tool.duration_ms} /></td></tr>)}
        </RecordsTable>
      </Card>}
      {data.providers.length > 0 && <ProviderCalls calls={data.providers} t={t} zone={zone} />}
      {data.sources.length > 0 && <Card><CardContent><Citations sources={data.sources} t={t} /></CardContent></Card>}
      {data.logs.length > 0 && <Card><CardHeader><CardTitle>{t.diagnostics}</CardTitle></CardHeader>
        <CardContent><Logs logs={data.logs} zone={zone} t={t} /></CardContent></Card>}
    </div>
  )
}
