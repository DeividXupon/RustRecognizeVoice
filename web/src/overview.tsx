import { Activity, CircleAlert, Clock3, MessagesSquare, Radio, RotateCw } from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from './ui/card'
import { duration, label, timestamp, type Labels, type OverviewData, type Snapshot } from './api'
import { Logs, QueryState, Status, useQuery } from './observe'

type Props = { live: Snapshot; t: Labels; zone?: string }

function MicrophoneChart({ live, t }: Pick<Props, 'live' | 't'>) {
  const samples = live.levels ?? []
  const bars: (number | null)[] = [
    ...Array(Math.max(0, 12 - samples.length)).fill(null),
    ...samples,
  ]
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t.mic}</CardTitle>
        <CardDescription>{t.signal}</CardDescription>
      </CardHeader>
      <CardContent className="chart-content">
        <div className="chart" role="img" aria-label={t.signal + ' (dBFS)'}>
          <div className="y-axis">
            {[0, -20, -40, -60, -80].map((db) => (
              <span key={db}>{db} dB</span>
            ))}
          </div>
          <div className="plot">
            {bars.map((db, i) => (
              <div
                key={i}
                className="bar-slot"
                title={db === null ? undefined : db + ' dBFS'}
              >
                {db !== null && (
                  <span
                    style={{
                      height:
                        Math.max(1, Math.min(100, (db + 80) * 1.25)) + '%',
                    }}
                  />
                )}
              </div>
            ))}
            {bars.every((value) => value === null) && (
              <small className="no-signal">{t.noSignal}</small>
            )}
          </div>
          <div className="x-axis">
            <span>−12 s</span>
            <span>−8 s</span>
            <span>−4 s</span>
            <span>{t.now}</span>
          </div>
        </div>
      </CardContent>
    </Card>
  )
}

export function Overview({ live, t, zone }: Props) {
  const { data, error, refresh } = useQuery<OverviewData>('overview', 6000)
  const metrics = [
    { label: t.phase, value: t[live.phase], hint: live.service || t.local, icon: Activity },
    { label: t.turns, value: data?.stats.turns ?? t.none, hint: t.lastDay, icon: MessagesSquare },
    { label: t.latency, value: duration(data?.p95_ms), hint: 'P95 · ' + t.lastDay, icon: Clock3 },
    { label: t.failures, value: data?.stats.errors ?? t.none, hint: t.lastDay, icon: CircleAlert },
  ]
  return (
    <div className="stack">
      {live.failure && <section className="issue">
        <CircleAlert size={18} />
        <div><strong>{t.failure}</strong><p>{live.failure}</p></div>
      </section>}
      <div className="stats">
        {metrics.map(({ label, value, hint, icon: Icon }) => <Card key={label}>
          <CardHeader className="metric-header"><CardTitle>{label}</CardTitle><Icon size={16} /></CardHeader>
          <CardContent><div className="metric">{value}</div><div className="metric-hint">{hint}</div></CardContent>
        </Card>)}
      </div>
      <div className="detail-grid with-chart">
        <MicrophoneChart live={live} t={t} />
        <Card>
          <CardHeader><CardTitle>{t.integrations}</CardTitle><CardDescription>{t.recentProviders}</CardDescription></CardHeader>
          <CardContent>
            {!data ? <QueryState error={error} refresh={refresh} t={t} />
              : data.services.length === 0 ? <p className="empty">{t.noProviderCalls}</p>
              : <ul className="record-list">{data.services.map((row) => <li key={row.provider + row.capability}>
                <div><strong>{row.provider}</strong><small>{label(t, row.capability)} · {duration(row.duration_ms)}</small></div>
                <Status value={row.outcome} t={t} />
              </li>)}</ul>}
          </CardContent>
        </Card>
      </div>
      {data && <div className="detail-grid">
        <Card>
          <CardHeader><CardTitle>{t.currentRun}</CardTitle></CardHeader>
          <CardContent>
            {data.run ? <div className="run-summary">
              <Status value={data.run.outcome} t={t} />
              <span>{label(t, data.run.mode)} · v{data.run.version}</span>
              <small>{timestamp(data.run.started_at, zone)}</small>
            </div> : <p className="empty">{t.noActivity}</p>}
            <ul className="summary-items">
              <li><Radio size={16} /><span>{t.activations}</span><strong>{data.stats.wakes}</strong></li>
              <li><MessagesSquare size={16} /><span>{t.emptyActivations}</span><strong>{data.stats.empty_wakes}</strong></li>
              <li><RotateCw size={16} /><span>{t.restarts}</span><strong>{data.stats.restarts}</strong></li>
            </ul>
          </CardContent>
        </Card>
        <Card>
          <CardHeader><CardTitle>{t.recentErrors}</CardTitle></CardHeader>
          <CardContent>{data.errors.length > 0 ? <Logs logs={data.errors} zone={zone} t={t} /> : <p className="empty">{t.noRecentErrors}</p>}</CardContent>
        </Card>
      </div>}
    </div>
  )
}
