import type { Provider, TurnDetails } from './api'

export type Phase = 'capture' | 'transcription' | 'speaker' | 'routing' | 'tool' | 'writer' | 'waiting' | 'synthesis' | 'playback'

export const phaseTone: Record<Phase, string> = {
  capture: '#5573eb',
  transcription: '#149e91',
  speaker: '#75849e',
  routing: '#8554d8',
  tool: '#367fbe',
  writer: '#bb4e9c',
  waiting: '#d7932b',
  synthesis: '#128caf',
  playback: '#23945e',
}

const marks: Record<string, [Phase, string]> = {
  capture_started: ['capture', '#455ac7'],
  last_user_speech: ['capture', '#5776eb'],
  turn_end: ['capture', '#529ce4'],
  stt_final: ['transcription', '#149e91'],
  routing_started: ['routing', '#7b59ce'],
  routing_finished: ['routing', '#9c6ee8'],
  llm_started: ['writer', '#9b4c96'],
  llm_first_token: ['writer', '#b64da4'],
  llm_done: ['writer', '#d45f91'],
  tts_started: ['synthesis', '#3f92bc'],
  tts_first_audio: ['synthesis', '#129fb5'],
  preset_started: ['waiting', '#d7932b'],
  preset_drained: ['waiting', '#edb958'],
  reply_started: ['playback', '#27a976'],
  reply_drained: ['playback', '#238856'],
}

const markOrder = Object.keys(marks)

export type Milestone = {
  id: string
  at: number
  from: number
  tone: string
  phase?: Phase
}

function milestoneStyle(id: string): [Phase | undefined, string] {
  if (Object.hasOwn(marks, id)) return marks[id]
  if (id.startsWith('research_')) return ['tool', phaseTone.tool]
  if (id.startsWith('preset_') || id.startsWith('thinking_')) return ['waiting', phaseTone.waiting]
  return [undefined, '#79869e']
}

function offset(seconds: number, start: number) {
  return Math.round((seconds - start) * 100_000) / 100
}

export function turnMilestones(data: TurnDetails): Milestone[] {
  const rows = new Map(
    Object.entries(data.turn.marks_ms).filter(([, time]) => Number.isFinite(time) && time >= 0),
  )
  const recordedEnd = Math.max(0, ...rows.values())
  const routing = data.providers.filter(call => ['routing', 'tool_selection'].includes(call.capability))
  const spans = routing.flatMap(call => {
    if (call.occurred_at == null || !Number.isFinite(call.duration_ms) || call.duration_ms < 0) return []
    const from = offset(call.occurred_at, data.turn.started_at)
    const until = from + call.duration_ms
    return from >= 0 && until <= recordedEnd + 1 ? [[from, Math.min(until, recordedEnd)]] : []
  })
  if (spans.length) {
    if (!rows.has('routing_started')) rows.set('routing_started', Math.min(...spans.map(span => span[0])))
    if (!rows.has('routing_finished')) rows.set('routing_finished', Math.max(...spans.map(span => span[1])))
  }

  let previous = 0
  return [...rows]
    .sort(([a, first], [b, second]) => first - second || markOrder.indexOf(a) - markOrder.indexOf(b))
    .map(([id, at]) => {
      const [phase, tone] = milestoneStyle(id)
      const result = { id, at, from: previous, phase, tone }
      previous = at
      return result
    })
}

const capabilities: Record<Phase, string[]> = {
  capture: [],
  transcription: ['stt'],
  speaker: ['speaker'],
  routing: ['routing', 'tool_selection'],
  tool: ['research', 'weather', 'holidays', 'reminders'],
  writer: ['writer'],
  waiting: [],
  synthesis: ['tts'],
  playback: [],
}

type Tool = TurnDetails['tools'][number]
export type FlowStep = {
  id: Phase
  parentId: Phase | null
  marks: Milestone[]
  calls: Provider[]
  tools: Tool[]
  routes: string[]
  outcome?: string
}

function record(value: unknown): Record<string, unknown> | undefined {
  return value && typeof value === 'object' ? value as Record<string, unknown> : undefined
}

function recordedMessage(call: Provider) {
  if (call.outcome !== 'done') return undefined
  const choices = record(call.diagnostics?.response?.body)?.choices
  return Array.isArray(choices) ? record(record(choices[0])?.message) : undefined
}

function identifier(value: unknown): string | undefined {
  return typeof value === 'string' && /^[\w.-]{1,100}$/.test(value) ? value : undefined
}

export function recordedRoutes(call: Provider): string[] {
  const steps = record(recordedMessage(call)?.content)?.steps
  if (!Array.isArray(steps)) return []
  return steps.flatMap(step => {
    const path = identifier(record(step)?.path)
    return path ? [path] : []
  })
}

export function recordedTool(call: Provider): string | undefined {
  const calls = recordedMessage(call)?.tool_calls
  return Array.isArray(calls) ? identifier(record(record(calls[0])?.function)?.name) : undefined
}

export function turnFlow(data: TurnDetails, milestones: Milestone[]): FlowStep[] {
  const steps: FlowStep[] = []
  let parent: Phase | null = null
  function add(id: Phase, parentId: Phase | null) {
    const phaseMarks = milestones.filter(mark => mark.phase === id)
    const calls = data.providers.filter(call => capabilities[id].includes(call.capability))
    const tools = id === 'tool' ? data.tools : []
    const routeEvents = id === 'routing' ? data.routing_trace ?? [] : []
    if (!phaseMarks.length && !calls.length && !tools.length && !routeEvents.length && !(id === 'routing' && data.request?.events.length)) return false
    const routes = routeEvents.length
      ? routeEvents.filter(event => event.stage === 'dispatch').flatMap(event => event.routes)
      : id === 'routing' ? calls.flatMap(recordedRoutes) : []
    steps.push({
      id, parentId, marks: phaseMarks, calls, tools,
      routes: [...new Set(routes)],
      outcome: tools.at(-1)?.outcome ?? (routeEvents.length ? undefined : calls.at(-1)?.outcome),
    })
    return true
  }
  for (const id of ['capture', 'transcription', 'routing', 'tool', 'writer', 'synthesis', 'playback'] as const) {
    if (add(id, parent)) parent = id
  }
  const anchor = (...ids: Phase[]) => ids.find(id => steps.some(step => step.id === id)) ?? steps[0]?.id ?? null
  add('speaker', anchor('capture', 'transcription'))
  add('waiting', anchor('routing', 'transcription', 'capture'))
  return steps
}
