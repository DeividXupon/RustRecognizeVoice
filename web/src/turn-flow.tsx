import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react'
import { Maximize, ZoomIn, ZoomOut } from 'lucide-react'
import { OrgChart } from 'd3-org-chart'
import { duration, label, type Labels, type TurnDetails } from './api'
import { IntentFlow, intentSteps } from './intent-flow'
import { Status, TimeValue } from './observe'
import { Button } from './ui/button'
import { SelectField } from './ui/select'
import { phaseTone, type FlowStep, type Phase } from './turn-trace'

type ChartNode = { id: Phase; parentId: Phase | null; title: string; subtitle: string }

const entities: Record<string, string> = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }

function escapeHtml(text: string) {
  return text.replace(/[&<>"']/g, character => entities[character])
}

export default function TurnFlow({ steps, data, t }: { steps: FlowStep[]; data: TurnDetails; t: Labels }) {
  const id = useId()
  const canvas = useRef<HTMLDivElement>(null)
  const chart = useRef<OrgChart<ChartNode> | null>(null)
  const intentButton = useRef<HTMLButtonElement>(null)
  const [selection, setSelection] = useState<Phase>(steps[0].id)
  const [view, setView] = useState<'overview' | 'intent'>('overview')
  const routing = intentSteps(data, t)
  const hasIntent = routing.length > 0
  const showIntent = hasIntent && view === 'intent'
  const step = steps.find(item => item.id === selection) ?? steps[0]
  const selected = useRef(step.id)
  selected.current = step.id
  const nodes = JSON.stringify(steps.map(({ id, parentId, calls, marks }) => {
    const last = marks.at(-1)?.at
    const timing = last == null ? '' : marks.length === 1 ? '+' + duration(last) : duration(last - marks[0].at)
    return {
      id, parentId, title: t.flowPhases[id],
      subtitle: calls.length === 1 ? calls[0].provider + ' · ' + duration(calls[0].duration_ms) : timing,
    }
  }))

  function selectStage(stage: Phase) {
    setSelection(stage)
    if (stage === 'routing' && hasIntent) {
      setView('intent')
      intentButton.current?.focus()
    }
  }

  function selectWithKeyboard(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== 'Enter' && event.key !== ' ') return
    if (!(event.target instanceof HTMLElement)) return
    const nodeId = event.target.closest<HTMLElement>('[data-flow-node]')?.dataset.flowNode
    const target = steps.find(item => item.id === nodeId)
    if (!target) return
    // Org Chart uses these keys to collapse branches. The card's button selects its details.
    event.preventDefault()
    event.stopPropagation()
    selectStage(target.id)
  }

  function updateSelection(host: HTMLElement) {
    for (const node of host.querySelectorAll<HTMLElement>('[data-flow-node]')) {
      node.setAttribute('aria-pressed', String(node.dataset.flowNode === selected.current))
    }
  }

  useEffect(() => {
    const host = canvas.current
    if (!host) return
    const motion = !window.matchMedia('(prefers-reduced-motion: reduce)').matches
    const graph = new OrgChart<ChartNode>()
      .container('#' + CSS.escape(id))
      .data(JSON.parse(nodes) as ChartNode[])
      .initialExpandLevel(20)
      .compact(false)
      .nodeWidth(() => 146)
      .nodeHeight(() => 70)
      .childrenMargin(() => 26)
      .siblingsMargin(() => 14)
      .neighbourMargin(() => 20)
      .duration(motion ? 180 : 0)
      .scaleExtent([0.18, 3])
      .onNodeClick(node => selectStage(node.data.id))
      .nodeContent(({ data }) => `
        <button type="button" class="flow-node" data-flow-node="${data.id}" style="--trace-tone: ${phaseTone[data.id]}">
          <span class="flow-node-dot" aria-hidden="true"></span>
          <strong>${escapeHtml(data.title)}</strong>
          ${data.subtitle ? `<small>${escapeHtml(data.subtitle)}</small>` : ''}
        </button>
      `)
    chart.current = graph
    let width = 0
    let height = 0
    const draw = () => {
      if (!host.clientWidth || (width === host.clientWidth && height === host.clientHeight)) return
      width = host.clientWidth
      height = host.clientHeight
      graph.svgHeight(height).layout(width < 675 ? 'top' : 'left').render().fit({ animate: false })
      updateSelection(host)
    }
    const resize = new ResizeObserver(draw)
    resize.observe(host)
    draw()
    return () => {
      resize.disconnect()
      graph.clear()
      host.replaceChildren()
      chart.current = null
    }
  }, [id, nodes, hasIntent, showIntent])

  useEffect(() => {
    if (canvas.current) updateSelection(canvas.current)
  }, [step.id])

  return (
    <section className="turn-flow" aria-labelledby={id + '-title'}>
      <div className="turn-flow-header">
        <div>
          <h2 id={id + '-title'}>{t.flowTitle}</h2>
          <p>{showIntent ? t.flowIntentHint : t.flowHint}</p>
        </div>
        {hasIntent && <div className="turn-flow-views" role="group" aria-label={t.flowTitle}>
          <Button variant="outline" size="sm" aria-pressed={!showIntent} onClick={() => setView('overview')}>{t.flowOverview}</Button>
          <Button ref={intentButton} variant="outline" size="sm" aria-pressed={showIntent} onClick={() => setView('intent')}>{t.flowIntent}</Button>
        </div>}
        {!showIntent && <div className="turn-flow-controls">
          <Button variant="outline" size="icon" title={t.flowZoomOut} aria-label={t.flowZoomOut} onClick={() => chart.current?.zoomOut()}><ZoomOut size={16} /></Button>
          <Button variant="outline" size="icon" title={t.flowZoomIn} aria-label={t.flowZoomIn} onClick={() => chart.current?.zoomIn()}><ZoomIn size={16} /></Button>
          <Button variant="outline" size="icon" title={t.flowFit} aria-label={t.flowFit} onClick={() => chart.current?.fit()}><Maximize size={16} /></Button>
        </div>}
      </div>
      {showIntent ? <IntentFlow steps={routing} start={data.request?.started_at ?? data.turn.started_at}
        elapsedLabel={data.request ? t.flowRequestElapsed : t.flowElapsed}
        turnId={data.turn.id} localPayloads={data.request_payloads_local === true} t={t} /> : <>
        <div className="turn-flow-canvas" id={id} ref={canvas} onKeyDownCapture={selectWithKeyboard} />
        <label className="flow-stage-picker">
          {t.providerOperation}
          <SelectField label={t.providerOperation} value={step.id} onChange={value => {
            const target = steps.find(item => item.id === value)
            if (target) selectStage(target.id)
          }} options={steps.map(item => ({ value: item.id, label: t.flowPhases[item.id] }))} />
        </label>
        <div className="turn-flow-detail" aria-live="polite">
          <div className="turn-flow-detail-title">
            <span className="trace-dot" style={{ background: phaseTone[step.id] }} aria-hidden="true" />
            <h3>{t.flowPhases[step.id]}</h3>
            {step.outcome && <Status value={step.outcome} t={t} />}
          </div>
          {step.routes.length > 0 && <div className="flow-routes">
            <strong>{t.flowRoute}</strong>
            {step.routes.map(route => <code key={route}>{route}</code>)}
          </div>}
          <ul className="flow-evidence">
            {step.marks.map(mark => <li key={mark.id}><span>{label(t, mark.id)}</span><TimeValue ms={mark.at} /></li>)}
            {step.calls.map(call => <li key={call.id}>
              <span>
                {call.provider}
                {call.diagnostics?.operation && <small>{(t.providerOperations as Record<string, string>)[call.diagnostics.operation] ?? call.diagnostics.operation}</small>}
              </span>
              <Status value={call.outcome} t={t} />
              <TimeValue ms={call.duration_ms} />
            </li>)}
            {step.tools.map(tool => <li key={tool.id}>
              <span>{label(t, tool.tool)}</span>
              <Status value={tool.outcome} t={t} />
              <TimeValue ms={tool.duration_ms} />
            </li>)}
          </ul>
        </div>
      </>}
    </section>
  )
}
