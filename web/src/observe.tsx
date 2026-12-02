import { useEffect, useState, type ReactNode } from 'react'
import { ChevronLeft, ChevronRight, ExternalLink, RefreshCw } from 'lucide-react'
import { duration, label, read, timestamp, type Labels, type Log, type Source } from './api'
import { Button } from './ui/button'

export function useQuery<T>(path: string, poll = 0) {
  const [result, setResult] = useState<{ path: string; data?: T; error?: boolean }>()
  const [version, setVersion] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function update() {
      try {
        const data = await read<T>(path, controller.signal)
        if (!controller.signal.aborted) setResult({ path, data })
      } catch {
        if (!controller.signal.aborted) setResult({ path, error: true })
      } finally {
        if (poll && !controller.signal.aborted) timer = setTimeout(update, poll)
      }
    }
    void update()
    return () => {
      controller.abort()
      clearTimeout(timer)
    }
  }, [path, poll, version])
  return {
    data: result?.path === path ? result.data : undefined,
    error: result?.path === path && result.error,
    refresh: () => setVersion((value) => value + 1),
  }
}

export function QueryState({ error, refresh, t }: { error?: boolean; refresh: () => void; t: Labels }) {
  return (
    <div className="status-block" role="status">
      <p>{error ? t.storage_unavailable : t.loadingData}</p>
      {error && <Button variant="outline" onClick={refresh}><RefreshCw size={14} /> {t.retry}</Button>}
    </div>
  )
}

export function Status({ value, t }: { value: string; t: Labels }) {
  const group = ['failed', 'error', 'degraded', 'uncertain', 'lost', 'missed'].includes(value)
    ? 'danger'
    : ['done', 'completed', 'committed', 'success', 'ready', 'applied', 'confirmed', 'recovered', 'recognized', 'scheduled'].includes(value)
      ? 'success'
      : 'neutral'
  return <span className={'status-pill ' + group}>{label(t, value)}</span>
}

export function Pages({ previous, next, t }: { previous?: () => void; next?: () => void; t: Labels }) {
  if (!previous && !next) return null
  return (
    <nav className="paging" aria-label={t.pages}>
      <Button disabled={!previous} variant="outline" size="sm" onClick={previous}><ChevronLeft size={14} /> {t.previous}</Button>
      <Button disabled={!next} variant="outline" size="sm" onClick={next}>{t.next} <ChevronRight size={14} /></Button>
    </nav>
  )
}

export function RecordsTable({ columns, children }: { columns: string[]; children: ReactNode }) {
  return (
    <div className="records-scroll" tabIndex={0}>
      <table className="records">
        <thead><tr>{columns.map((name) => <th key={name} scope="col">{name}</th>)}</tr></thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  )
}

export const turnLink = (id: string) => '#timeline/' + encodeURIComponent(id)

export function Citations({ sources, t }: { sources: Source[]; t: Labels }) {
  if (sources.length === 0) return null
  return (
    <div className="citations">
      <strong>{t.sources}</strong>
      <ul>
        {sources.map((source, index) => /^https?:\/\//i.test(source.url) && (
          <li key={index}><a href={source.url} target="_blank" rel="noopener noreferrer">
            <ExternalLink size={13} /> {source.title}
          </a></li>
        ))}
      </ul>
    </div>
  )
}

export function Logs({ logs, zone, t }: { logs: Log[]; zone?: string; t: Labels }) {
  return (
    <ul className="record-list">
      {logs.map((log) => (
        <li key={log.id ?? log.code + log.occurred_at}>
          <div>
            <strong>{label(t, log.component)}</strong>
            <p>{label(t, log.code) === log.code.replaceAll('_', ' ') ? log.message : label(t, log.code)}</p>
            <small>{timestamp(log.occurred_at, zone)} · {log.code}</small>
          </div>
          {log.turn_id && <a className="record-link" href={turnLink(log.turn_id)}>{t.openTurn}</a>}
        </li>
      ))}
    </ul>
  )
}

export function TimeValue({ ms }: { ms: number | null | undefined }) {
  return <span className="number">{duration(ms)}</span>
}
