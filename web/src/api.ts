import en from './locales/en.json'
import pt from './locales/pt-BR.json'

export type Labels = typeof en
export const catalog = (language: string): Labels =>
  language.toLowerCase().startsWith('pt') ? pt : en
export type Field =
  | 'ui_language'
  | 'speech_language'
  | 'stt'
  | 'voice_id'
  | 'project_id'
  | 'timezone'
  | 'weather_location'
  | 'units'
export type Settings = {
  values: Record<Field, string>
  key_configured: boolean
  google_configured: boolean
  locked: string[]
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
  return Object.hasOwn(t, key) ? t[key as keyof Labels] : t.denied
}
