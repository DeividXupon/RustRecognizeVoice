import en from './locales/en.json'
import pt from './locales/pt-BR.json'

export type Labels = typeof en
export const catalog = (language: string): Labels =>
  language.toLowerCase().startsWith('pt') ? pt : en
export type Capability = 'tts' | 'stt' | 'speaker_identification' | 'llm' | 'router'
export type FallbackKey = `${Capability}_fallbacks`

export type Field =
  | 'ui_language'
  | 'speech_language'
  | 'stt'
  | 'llm'
  | 'gemini_model'
  | 'kilo_model'
  | 'voice_id'
  | 'piper_voice'
  | 'project_id'
  | 'timezone'
  | 'weather_location'
  | 'units'
  | 'holiday_region'
  | 'tts_model'
  | 'speaker_identification'
  | 'router'
  | 'router_model'
  | 'kilo_router_model'
  | 'groq_router_model'
  | 'openrouter_router_model'
  | 'research_enabled'
  | 'search_engines'
  | 'exa_model'
  | 'claude_model'
  | 'claude_router_model'
  | 'claude_search_model'
  | 'openai_model'
  | 'openai_router_model'
  | 'openai_search_model'
  | 'openai_stt_model'
  | 'openai_tts_model'
  | 'openai_voice'
  | 'searxng_url'
  | 'windows_output_device'
  | 'conversation_initial_minutes'
  | 'conversation_extension_minutes'
  | 'max_replans'
export type Settings = {
  values: Record<Field, string> & { tts_provider?: string } & Partial<Record<FallbackKey, string>>
  exa_models: [string, string][]
  tts_provider?: string
  piper_voices: [string, string][]
  key_configured: boolean
  kilo_key_configured: boolean
  groq_key_configured: boolean
  anthropic_key_configured: boolean
  openai_key_configured: boolean
  exa_key_configured: boolean
  openrouter_key_configured: boolean
  google_configured: boolean
  locked: string[]
  revisions: { id: number; saved_at: number; origin: string; state: string; completed_at: number | null; fields: string[] }[]
}
export type Snapshot = {
  phase:
    | 'starting'
    | 'listening'
    | 'capturing'
    | 'processing'
    | 'speaking'
    | 'error'
  apply: 'idle' | 'applied' | 'pending' | 'restarting' | 'failed'
  levels?: (number | null)[]
  session_id?: string
  failure: string
  service: string
  turns: { user: string; assistant: string }[]
}

export async function readSettings(): Promise<Settings> {
  const response = await fetch('/api/settings', { cache: 'no-store' })
  if (!response.ok) throw new Error('load_failed')
  return response.json()
}

export function post<T = void>(
  path: string,
  fields: Record<string, string>,
): Promise<T>
export async function post(
  path: string,
  fields: Record<string, string>,
): Promise<unknown> {
  const response = await fetch('/api/' + path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(fields),
  })
  if (response.ok) return response.status === 204 ? undefined : response.json()
  const data = await response.json().catch(() => ({}))
  throw new Error(data.error || 'denied')
}

export function message(error: unknown, t: Labels) {
  const key = error instanceof Error ? error.message : 'denied'
  return Object.hasOwn(t, key) && typeof t[key as keyof Labels] === 'string'
    ? String(t[key as keyof Labels])
    : t.denied
}

export type PageResult<T> = { items: T[]; next_offset: number | null }
export type Source = { title: string; url: string; search_position: number }
export type Turn = {
  id: string
  question: string
  answer: string
  interrupted: boolean
  metrics_id: string | null
  sources: Source[]
}
export type ConversationData = PageResult<Turn> & {
  session: { id: string; started_at: number; expires_at: number } | null
}
export type Session = {
  id: string
  started_at: number
  expires_at: number
  ended_at: number | null
  turn_count: number
  summary: string
  active: boolean
}
export type ActivityRow = {
  id: string
  at: number
  kind: string
  component: string
  status: string
  detail: string | null
  turn_id: string | null
  duration_ms: number | null
}
export type ActivityData = { items: ActivityRow[]; next_cursor: string | null }
export type Provider = {
  id: string
  provider: string
  capability: string
  model: string | null
  outcome: string
  error_code: string | null
  duration_ms: number
  occurred_at?: number
  usage?: Record<string, number> | null
  diagnostics?: {
    operation?: string
    local_error?: string
    response?: {
      reason?: string
      http_status?: number
      provider_code?: number
      retry_after_s?: number
      body?: unknown
      truncated?: boolean
      validation?: Record<string, unknown>
      transport_error?: string
      transport_message?: string
    }
  } | null
}
export type Log = {
  id: string
  occurred_at: number
  component: string
  severity: string
  code: string
  message: string
  turn_id?: string | null
}
export type OverviewData = {
  run: { id: string; mode: string; version: string; started_at: number; outcome: string } | null
  stats: { turns: number; wakes: number; empty_wakes: number; errors: number; restarts: number }
  p50_ms: number | null
  p95_ms: number | null
  services: Provider[]
  errors: Log[]
}
export type RoutingEvent = {
  id: number
  occurred_at: number
  stage: keyof Labels['flowIntentStages']
  routes: string[]
  tool: string | null
}
export type RequestEvent = {
  id: number
  occurred_at: number
  iteration: number
  stage: string
  status: string
  duration_ms: number | null
  decision: string | null
  tool: string | null
  outcome: string | null
  retry_count: number | null
  has_payload: boolean
}
export type TurnDetails = {
  turn: {
    id: string
    worker_turn_id: number
    started_at: number
    trigger: string
    outcome: string
    response_latency_ms: number | null
    marks_ms: Record<string, number>
  }
  providers: Provider[]
  tools: { id: string; tool: string; step: number | null; occurred_at: number; outcome: string; duration_ms: number; error_code: string | null }[]
  routing_trace?: RoutingEvent[]
  request_payloads_local?: boolean
  request?: {
    id: string
    status: string
    max_replans: number
    replan_count: number
    started_at: number
    updated_at: number
    finished_at: number | null
    usage: Record<string, number>
    events: RequestEvent[]
  } | null
  logs: Log[]
  sources: Source[]
  wake: { detector: string; score: number | null; threshold: number | null; recognized: number | null }[]
}
export type Reminder = {
  sequence: string
  title?: string
  slot: string
  due_at: number
  status: string
  attempts: number
  next_attempt: number
}
export type AgendaData = PageResult<{
  id: string
  date: string
  time: string
  title: string
  description: string
  timezone: string
  author_name: string
  reminders: Reminder[]
}> & { month: string; cancelled: Reminder[] }
export type Person = {
  id: string
  name: string
  context: string
  voices: number
  recordings: number
  notification_status: string
  test_status: string | null
  confirmed_at: number | null
  confirmation_source: string | null
  scheduled_for: number | null
}

export async function read<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch('/api/' + path, { cache: 'no-store', signal })
  const data = await response.json()
  if (!response.ok) throw new Error(data.error || 'storage_unavailable')
  return data
}

export function label(t: Labels, value: string) {
  const dictionary = t.labels as Record<string, string>
  return Object.hasOwn(dictionary, value) ? dictionary[value] : value.replaceAll('_', ' ')
}

export function timestamp(at: number, zone?: string) {
  try {
    return new Intl.DateTimeFormat(document.documentElement.lang, {
      dateStyle: 'short', timeStyle: 'medium', timeZone: zone && zone !== 'auto' ? zone : undefined,
    }).format(new Date(at * 1000))
  } catch {
    return new Date(at * 1000).toLocaleString()
  }
}

export const duration = (ms: number | null | undefined) =>
  ms == null ? '—' : ms >= 1000 ? (ms / 1000).toFixed(2) + ' s' : ms.toFixed(0) + ' ms'
