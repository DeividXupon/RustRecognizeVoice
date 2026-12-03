import { useState, type ReactNode } from 'react'
import { duration, label, type Labels, type Provider, type RequestEvent, type TurnDetails } from './api'
import { JsonPreview } from './json-preview'
import { QueryState, Status, useQuery } from './observe'
import { recordedRoutes, recordedTool } from './turn-trace'

type IntentStep = {
  id: string
  title: string
  at?: number
  routes?: string[]
  tool?: string | null
  service?: string
  durationMs?: number
  iteration?: number
  retries?: number
  outcome?: string
  error?: string | null
  checkpointId?: number
  outputUnavailable?: boolean
  providerJson?: unknown
}

const stageStarts = new Map([
  ['resolved_context', 'contextualizing'],
  ['structured_intent', 'understanding'],
  ['policy', 'deciding'],
  ['evaluation', 'evaluating'],
])

const providerOutputs = new Map([
  ['context_resolver', 'resolved_context'],
  ['understand_intent', 'structured_intent'],
  ['decide_policy', 'policy'],
  ['evaluate_result', 'evaluation'],
])

const outputStages = new Set([
  ...stageStarts.keys(), 'input', 'resumed_input', 'executing', 'tool_result',
  'candidate', 'replanning', 'awaiting_user', 'result', 'stage_failure', 'context_reset',
])

function requestSteps(events: RequestEvent[], t: Labels): IntentStep[] {
  const starts = new Map<string, number>()
  const replaced = new Set<number>()
  for (const event of events) {
    if (event.stage === 'input' || event.stage === 'resumed_input') starts.clear()
    const start = stageStarts.get(event.stage)
    if (!start) {
      starts.set(`${event.iteration}:${event.stage}`, event.id)
      continue
    }
    const key = `${event.iteration}:${start}`
    const startId = starts.get(key)
    if (startId != null) replaced.add(startId)
    starts.delete(key)
  }
  return events.filter(event => !replaced.has(event.id)).map(event => ({
    id: `request-${event.id}`,
    title: (t.flowRequestStages as Record<string, string>)[event.stage] ?? label(t, event.stage),
    at: event.occurred_at,
    routes: event.decision ? [label(t, event.decision)] : undefined,
    tool: event.tool,
    durationMs: event.duration_ms ?? undefined,
    iteration: event.iteration || undefined,
    retries: event.retry_count || undefined,
    outcome: event.outcome ?? (stageStarts.has(event.stage) ? 'completed' : event.status),
    checkpointId: event.has_payload ? event.id : undefined,
    outputUnavailable: !event.has_payload && outputStages.has(event.stage),
  }))
}

function providerStep(call: Provider, t: Labels, legacy: boolean): IntentStep {
  const operation = call.diagnostics?.operation
  const response = call.diagnostics?.response
  return {
    id: `provider-${call.id}`,
    title: (operation && (t.providerOperations as Record<string, string>)[operation]) || label(t, call.capability),
    at: call.occurred_at,
    routes: legacy ? recordedRoutes(call) : [],
    tool: legacy ? recordedTool(call) : undefined,
    service: call.provider,
    durationMs: call.duration_ms,
    outcome: call.outcome,
    error: call.error_code,
    providerJson: response && Object.hasOwn(response, 'body') ? response.body : response,
  }
}

export function intentSteps(data: TurnDetails, t: Labels): IntentStep[] {
  const events = data.routing_trace ?? []
  const requestEvents = data.request?.events ?? []
  const calls = data.providers.filter(call => ['routing', 'tool_selection'].includes(call.capability))
  if (!events.length && !calls.length && !requestEvents.length) return []
  const measuredRecovery = calls.some(call => call.diagnostics?.operation === 'recover_transcript')
  const steps: IntentStep[] = events
    .filter(event => event.stage !== 'recovery_started' || !measuredRecovery)
    .map(event => ({
      id: `route-${event.id}`,
      title: t.flowIntentStages[event.stage],
      at: event.occurred_at,
      routes: event.routes,
      tool: event.tool,
      outcome: event.stage === 'clarification' ? 'pending' : event.stage === 'rejected' ? 'error' : undefined,
    }))
  steps.push(...requestSteps(requestEvents, t))
  const recordedStages = new Set(requestEvents.map(event => event.stage))
  const additionalCalls = calls.filter(call => {
    const stage = providerOutputs.get(call.diagnostics?.operation ?? '')
    return call.outcome !== 'done' || !stage || !recordedStages.has(stage)
  })
  const writing = data.providers.filter(call => call.capability === 'writer')
  steps.push(...[...additionalCalls, ...writing].map(call => providerStep(call, t, !events.length)))
  steps.push(...data.tools.map(tool => ({
    id: `tool-${tool.id}`,
    title: t.flowIntentTool,
    at: tool.occurred_at,
    tool: tool.tool,
    durationMs: tool.duration_ms,
    outcome: tool.outcome,
    error: tool.error_code,
  })))
  return steps.sort((a, b) => (a.at ?? Infinity) - (b.at ?? Infinity))
}

function StepJson({ children, t }: { children: ReactNode; t: Labels }) {
  const [open, setOpen] = useState(false)
  return <details className="intent-step-json" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>{t.flowStepJson}</summary>
    {open && children}
  </details>
}

function CheckpointJson({ turnId, eventId, t }: { turnId: string; eventId: number; t: Labels }) {
  const path = `request-events/${eventId}?` + new URLSearchParams({ turn_id: turnId })
  const { data, error, refresh } = useQuery<{ payload: unknown }>(path)
  if (!data) return <QueryState error={error} refresh={refresh} t={t} />
  if (data.payload == null) return <p role="status">{t.flowJsonUnavailable}</p>
  return <JsonPreview value={data.payload} label={t.flowStepJson} />
}

export function IntentFlow({ steps, start, elapsedLabel, turnId, localPayloads, t }: {
  steps: IntentStep[]; start: number; elapsedLabel: string; turnId: string; localPayloads: boolean; t: Labels
}) {
  const offset = (at: number | undefined) => at != null && at >= start ? '+' + duration((at - start) * 1000) : undefined
  return (
    <div className="intent-flow" tabIndex={0} role="region" aria-label={t.flowIntent}>
      {!localPayloads && steps.some(step => step.checkpointId != null) && <p className="intent-json-note">
        {t.flowJsonLocalOnly}{' '}
        <a className="record-link" href={`http://127.0.0.1:8765/#timeline/${encodeURIComponent(turnId)}`}>{t.flowJsonOpenLocal}</a>
      </p>}
      <ol className="intent-steps">
        {steps.map((step, index) => {
          const elapsed = offset(step.at)
          return <li key={step.id}>
            <span className="intent-sequence number" aria-hidden="true">{index + 1}</span>
            <div className="intent-step">
              <div className="intent-step-heading">
                <strong>{step.title}</strong>
                <span className="intent-step-timing">
                  {step.outcome && <Status value={step.outcome} t={t} />}
                  {elapsed && <small className="number" title={elapsedLabel}>{elapsed}</small>}
                </span>
              </div>
              {((step.routes?.length ?? 0) > 0 || step.tool) && <div className="flow-routes">
                {step.routes?.map((route, position) => <code key={position}>{route}</code>)}
                {step.tool && <code>{step.tool}</code>}
              </div>}
              {(step.service || step.durationMs != null || step.error || step.iteration || step.retries) && <div className="intent-step-evidence">
                {step.service && <span>{step.service}</span>}
                {step.iteration && <span>{t.requestIteration} {step.iteration}</span>}
                {step.retries && <span>{t.requestRetries} {step.retries}</span>}
                {step.durationMs != null && <span className="number" title={t.elapsed}>{duration(step.durationMs)}</span>}
                {step.error && <code title={t.providerInternalCode}>{step.error}</code>}
              </div>}
              {localPayloads && step.checkpointId != null && <StepJson t={t}>
                <CheckpointJson turnId={turnId} eventId={step.checkpointId} t={t} />
              </StepJson>}
              {step.outputUnavailable && <p className="intent-json-unavailable">{t.flowJsonUnavailable}</p>}
              {step.providerJson !== undefined && <StepJson t={t}>
                <JsonPreview value={step.providerJson} label={t.flowStepJson} />
              </StepJson>}
            </div>
          </li>
        })}
      </ol>
    </div>
  )
}
