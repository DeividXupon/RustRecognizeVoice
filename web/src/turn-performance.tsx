import { lazy, Suspense, useState, type CSSProperties } from 'react'
import { Timer } from 'lucide-react'
import { label, timestamp, type Labels, type TurnDetails } from './api'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from './ui/card'
import { Status, TimeValue } from './observe'
import { turnFlow, turnMilestones, type Milestone } from './turn-trace'

const TurnFlow = lazy(() => import('./turn-flow'))

export function TurnPerformance({ data, t, zone }: { data: TurnDetails; t: Labels; zone?: string }) {
  const marks = turnMilestones(data)
  const steps = turnFlow(data, marks)
  const timeline = marks
    .filter(mark => mark.id !== 'capture_started')
    .map((mark, index, events) => ({ ...mark, from: events[index - 1]?.at ?? 0 }))
  return (
    <>
      <Card className="turn-flow-card">
        <CardHeader>
          <CardTitle>{t.turnNumber} {data.turn.worker_turn_id}</CardTitle>
          <CardDescription>{timestamp(data.turn.started_at, zone)} · {label(t, data.turn.trigger)}</CardDescription>
        </CardHeader>
        <CardContent className="turn-summary">
          <Status value={data.turn.outcome} t={t} />
          <span>{t.latency} <strong><TimeValue ms={data.turn.response_latency_ms} /></strong></span>
          {data.request && <>
            <span>{t.requestStatus} <Status value={data.request.status} t={t} /></span>
            <span>{t.requestReplans} <strong>{data.request.replan_count} / {data.request.max_replans}</strong></span>
            {data.request.usage.totalTokenCount != null && <span>{label(t, 'totalTokenCount')} <strong>{data.request.usage.totalTokenCount}</strong></span>}
          </>}
          {data.wake.map(wake => <span key={wake.detector}>
            {t.detector} <strong>{wake.detector}</strong> · {t.score} {wake.score?.toFixed(6) ?? t.none} · {t.threshold} {wake.threshold?.toFixed(6) ?? t.none}
          </span>)}
        </CardContent>
        {steps.length > 0 && <CardContent>
          <Suspense fallback={<p role="status">{t.loadingData}</p>}>
            <TurnFlow steps={steps} data={data} t={t} />
          </Suspense>
        </CardContent>}
      </Card>
      {timeline.length > 0 && <TurnDuration marks={timeline} t={t} />}
    </>
  )
}

function TurnDuration({ marks, t }: { marks: Milestone[]; t: Labels }) {
  const [active, setActive] = useState<string>()
  const total = marks.at(-1)?.at ?? 0
  const selected = marks.find(mark => mark.id === active)
  const seconds = new Intl.NumberFormat(t.locale, { style: 'unit', unit: 'second', maximumFractionDigits: 3 })
  const inSeconds = (ms: number) => seconds.format(ms / 1000)
  function select(id: string) {
    setActive(value => value === id ? undefined : id)
  }

  function tone(mark: Milestone): CSSProperties {
    return { '--trace-tone': mark.tone } as CSSProperties
  }

  return (
    <Card className="turn-performance">
      <CardHeader>
        <CardTitle>{t.timelineStages}</CardTitle>
        <CardDescription>{t.timelineStagesHint}</CardDescription>
      </CardHeader>
      <CardContent>
        <ol className="trace-grid">
          {marks.map(mark => {
            const name = label(t, mark.id)
            const elapsed = inSeconds(mark.at)
            return <li key={mark.id}>
              <button type="button" className="trace-item" aria-pressed={mark.id === active}
                onClick={() => select(mark.id)} style={tone(mark)} title={name + ' · ' + elapsed}>
                <span className="trace-track">
                  {mark.at > mark.from && <span className="trace-track-span" aria-hidden="true"
                    style={{ left: (mark.from / total) * 100 + '%', width: ((mark.at - mark.from) / total) * 100 + '%' }} />}
                  <span className="trace-marker" aria-hidden="true" style={{ left: (total ? mark.at / total : 0) * 100 + '%' }} />
                  <span className="trace-label">{name}</span>
                </span>
                <span className="trace-time number">{elapsed}</span>
              </button>
            </li>
          })}
        </ol>
        <div className="trace-total">
          <div className="trace-total-heading">
            <h3><Timer size={16} />{t.timelineTotal}</h3>
            <strong className="number">{inSeconds(total)}</strong>
          </div>
          {total > 0 && <div className="trace-total-track" role="group" aria-label={t.timelineTotal}>
            {marks.filter(mark => mark.at > mark.from).map(mark => {
              const interval = inSeconds(mark.at - mark.from)
              const caption = label(t, mark.id) + ' · ' + interval
              const proportion = (mark.at - mark.from) / total
              return <button type="button" key={mark.id}
                aria-label={caption} title={caption} aria-pressed={mark.id === active}
                onClick={() => select(mark.id)} style={{ ...tone(mark), width: proportion * 100 + '%' }}>
                {proportion >= 0.12 && <span aria-hidden="true">{interval}</span>}
              </button>
            })}
          </div>}
          {selected && <p role="status">
            {label(t, selected.id)} · {t.timelineInterval} {inSeconds(selected.at - selected.from)}
          </p>}
        </div>
      </CardContent>
    </Card>
  )
}
