import { duration, label, type Labels, type Provider, type TurnDetails } from './api'
import { Status } from './observe'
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
}

function providerStep(call: Provider, t: Labels, legacy: boolean): IntentStep {
  const operation = call.diagnostics?.operation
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
  steps.push(...requestEvents.map(event => ({
    id: `request-${event.id}`,
    title: (t.flowRequestStages as Record<string, string>)[event.stage] ?? label(t, event.stage),
    at: event.occurred_at,
    routes: event.decision ? [label(t, event.decision)] : undefined,
    tool: event.tool,
    durationMs: event.duration_ms ?? undefined,
    iteration: event.iteration || undefined,
    retries: event.retry_count || undefined,
    outcome: event.outcome ?? event.status,
  })))
  const writing = data.providers.filter(call => call.capability === 'writer')
  steps.push(...[...calls, ...writing].map(call => providerStep(call, t, !events.length)))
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

export function IntentFlow({ steps, start, elapsedLabel, t }: { steps: IntentStep[]; start: number; elapsedLabel: string; t: Labels }) {
  const offset = (at: number | undefined) => at != null && at >= start ? '+' + duration((at - start) * 1000) : undefined
  return (
    <div className="intent-flow" tabIndex={0} role="region" aria-label={t.flowIntent}>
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
            </div>
          </li>
        })}
      </ol>
    </div>
  )
}
