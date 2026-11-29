import { Fragment, useState, type FormEvent } from 'react'
import { ExternalLink, LockKeyhole } from 'lucide-react'
import { Card, CardContent, CardHeader, CardTitle } from './ui/card'
import { Input } from './ui/input'
import { Button } from './ui/button'
import { post, message, timestamp, type Field, type Settings, type Labels } from './api'

import { Status } from './observe'
import { IntentModelCatalog } from './intent-model-catalog'

type FormProps = { settings: Settings; t: Labels; reload: () => Promise<void> }
type ProviderKey = 'kilo_api_key' | 'groq_api_key' | 'openrouter_api_key'

const routerModels: Record<string, Field> = {
  gemini: 'router_model',
  kilo: 'kilo_router_model',
  groq: 'groq_router_model',
  openrouter: 'openrouter_router_model',
}
const routerModelFields = Object.values(routerModels)

export function GoogleAccount({ settings, reload, t }: FormProps) {
  const [flow, setFlow] = useState<{ url: string; flow: string } | null>(null)
  const [code, setCode] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  async function connect(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    setNotice('')
    try {
      if (!flow) {
        const result = await post<{ url: string; flow: string }>(
          'google/start',
          {},
        )
        if (new URL(result.url).origin !== 'https://accounts.google.com')
          throw new Error('google_failed')
        setFlow(result)
      } else {
        await post('google/finish', { flow: flow.flow, code: code.trim() })
        setFlow(null)
        setCode('')
        await reload()
        setNotice(t.submitted)
      }
    } catch (error) {
      setFlow(null)
      setCode('')
      setNotice(message(error, t))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t.google}</CardTitle>
      </CardHeader>
      <CardContent>
        <form onSubmit={connect} className="fields">
          <p>{settings.google_configured ? t.connected : t.unconnected}</p>
          {settings.locked.includes('google') && <small>{t.locked}</small>}
          {flow && (
            <>
              <a
                className="auth-link"
                href={flow.url}
                target="_blank"
                rel="noopener noreferrer"
              >
                {t.openGoogle} <ExternalLink size={15} />
              </a>
              <label>
                {t.code}
                <Input
                  type="password"
                  autoComplete="off"
                  required
                  value={code}
                  onChange={(e) => setCode(e.target.value)}
                />
              </label>
            </>
          )}
          <div className="actions">
            <Button disabled={busy || settings.locked.includes('google')}>
              {busy ? t.opening : flow ? t.complete : t.connect}
            </Button>
            {flow && (
              <Button
                type="button"
                variant="outline"
                disabled={busy}
                onClick={async () => {
                  setBusy(true)
                  try { await post('google/cancel', {flow: flow.flow}) }
                  catch (error) { setNotice(message(error, t)) }
                  finally {setBusy(false)}
                  setFlow(null)
                  setCode('')
                }}
              >
                {t.cancel}
              </Button>
            )}
          </div>
          {notice && <p role="status">{notice}</p>}
        </form>
      </CardContent>
    </Card>
  )
}

export function SettingsForm({
  area,
  settings,
  reload,
  t,
}: FormProps & { area: 'services' | 'prefs' | 'google' | 'websearch' }) {
  const [draft, setDraft] = useState<
    Partial<Record<Field | 'api_key' | ProviderKey, string>>
  >({})
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const sections: Record<typeof area, Field[]> = {
    services: [
      'stt', 'voice_id', 'tts_model', 'speaker_identification', 'router',
      ...routerModelFields,
      'llm', 'kilo_model', 'windows_output_device',
    ],
    google: ['project_id'],
    websearch: ['research_enabled', 'search_engines', 'searxng_url'],
    prefs: ['ui_language', 'speech_language', 'timezone', 'holiday_region', 'weather_location', 'units',
      'conversation_initial_minutes', 'conversation_extension_minutes'],
  }
  const kiloSelected = (draft.llm ?? settings.values.llm) === 'kilo'
  const router = draft.router ?? settings.values.router
  const routerModel = routerModels[router] ?? routerModels.gemini
  const fields = sections[area].filter((key) => {
    if (key === 'kilo_model') return kiloSelected
    return !routerModelFields.includes(key) || key === routerModel
  })
  const credentials: { field: ProviderKey; configured: boolean; hint: string }[] = []
  if (area === 'services') {
    if (kiloSelected || router === 'kilo') {
      credentials.push({ field: 'kilo_api_key', configured: settings.kilo_key_configured, hint: t.kiloKeyHint })
    }
    if (router === 'groq') {
      credentials.push({ field: 'groq_api_key', configured: settings.groq_key_configured, hint: t.apiKeyRequired })
    }
    if (router === 'openrouter') {
      credentials.push({ field: 'openrouter_api_key', configured: settings.openrouter_key_configured, hint: t.apiKeyRequired })
    }
  }
  const options: Partial<Record<Field, [string, string][]>> = {
    ui_language: [
      ['en', 'English'],
      ['pt-BR', 'Português do Brasil'],
    ],
    stt: [
      ['elevenlabs', 'ElevenLabs'],
      ['google', 'Google'],
    ],
    llm: [['gemini', 'Gemini'], ['kilo', 'Kilo Gateway']],
    router: [['gemini', 'Gemini'], ['kilo', 'Kilo Gateway'], ['groq', 'Groq'], ['openrouter', 'OpenRouter']],
    tts_model: [['eleven_v4', 'Eleven v4'], ['eleven_v3', 'Eleven v3']],
    speaker_identification: [['elevenlabs', 'ElevenLabs'], ['none', t.disabled]],
    research_enabled: [['false', t.disabled], ['true', t.enabled]],
    search_engines: [
      ['ddgs,searxng', 'DDGS → SearXNG'], ['searxng,ddgs', 'SearXNG → DDGS'],
      ['ddgs', 'DDGS'], ['searxng', 'SearXNG'],
    ],
    units: [
      ['metric', t.metric],
      ['imperial', t.imperial],
    ],
  }
  async function save(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    setNotice('')
    try {
      const changed = Object.fromEntries(
        Object.entries(draft).filter(([key, value]) => {
          if (value === undefined) return false
          if (key === 'api_key') return Boolean(value)
          if (credentials.some(({ field }) => key === field)) return true
          return fields.includes(key as Field) && settings.values[key as Field] !== value
        }),
      )
      if (Object.keys(changed).length) await post('settings', changed)
      setDraft({})
      await reload()
    } catch (error) {
      setNotice(message(error, t))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Card>
      <CardContent>
        <form onSubmit={save} className="fields">
          {area === 'services' && (
            <dl className="service-list">
              <div>
                <dt>{t.voiceService}</dt>
                <dd>ElevenLabs</dd>
              </div>
            </dl>
          )}
          {fields.map((key) => {
            const value = draft[key] ?? settings.values[key] ?? ''
            const isGatewayModel = key === 'kilo_model' || (key === routerModel && router !== 'gemini')
            const props = {
              value,
              disabled: settings.locked.includes(key) || busy,
              onChange: (
                event: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>,
              ) => setDraft({ ...draft, [key]: event.target.value }),
            }
            return (
              <Fragment key={key}>
                <label>
                  {t[key]}
                  {options[key] ? (
                    <select {...props} aria-describedby={key === 'llm' && kiloSelected ? 'kilo-free-limit' : undefined}>
                      {options[key].map(([v, l]) => (
                        <option value={v} key={v}>
                          {l}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <Input
                      {...props}
                      spellCheck={false}
                      maxLength={isGatewayModel ? 128 : 256}
                      required={isGatewayModel}
                      placeholder={key === 'searxng_url' ? t.managedSearxng : undefined}
                    />
                  )}
                  {settings.locked.includes(key) ? (
                    <small>
                      <LockKeyhole size={12} /> {t.locked}
                    </small>
                  ) : (
                    key === 'timezone' && <small>{t.timeHint}</small>
                  )}
                </label>
                {key === routerModel && (router === 'groq' || router === 'openrouter') && (
                  <IntentModelCatalog key={router} provider={router} t={t}
                    disabled={busy || settings.locked.includes(routerModel)}
                    onSelect={(model) => setDraft((current) => ({ ...current, [routerModel]: model }))} />
                )}
                {key === 'llm' && kiloSelected && <small id="kilo-free-limit">{t.kiloFreeLimit}</small>}
                {key === 'kilo_model' && (
                  <a
                    className="auth-link"
                    href="https://kilo.ai/models"
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    {t.kiloModels} <ExternalLink size={15} />
                  </a>
                )}
              </Fragment>
            )
          })}
          {credentials.map(({ field, configured, hint }) => (
            <div className="fields" key={field}>
              <label>
                {t[field]}
                <span className="field-status">
                  {configured ? t.configured : t.missing}
                </span>
                <Input
                  type="password"
                  autoComplete="new-password"
                  maxLength={4096}
                  disabled={busy || settings.locked.includes(field)}
                  value={draft[field] ?? ''}
                  onChange={(event) =>
                    setDraft({ ...draft, [field]: event.target.value || undefined })
                  }
                />
                <small>{hint}</small>
                {settings.locked.includes(field) && <small>{t.locked}</small>}
                {draft[field] === '' && <small>{t.keyRemovalPending}</small>}
              </label>
              {configured && !settings.locked.includes(field) && (
                <div>
                  <Button
                    type="button"
                    variant="outline"
                    disabled={busy}
                    onClick={() => setDraft({
                      ...draft, [field]: draft[field] === '' ? undefined : '',
                    })}
                  >
                    {draft[field] === '' ? t.cancel : t.removeSavedKey}
                  </Button>
                </div>
              )}
            </div>
          ))}
          {area === 'services' && (
            <label>
              {t.api_key}
              <span className="field-status">
                {settings.key_configured ? t.configured : t.missing}
              </span>
              <Input
                type="password"
                autoComplete="new-password"
                disabled={busy || settings.locked.includes('api_key')}
                value={draft.api_key ?? ''}
                onChange={(e) =>
                  setDraft({ ...draft, api_key: e.target.value })
                }
              />
              {settings.locked.includes('api_key') ? (
                <small>{t.locked}</small>
              ) : (
                settings.key_configured && <small>{t.replace}</small>
              )}
            </label>
          )}
          <div>
            <Button disabled={busy || !Object.values(draft).some((value) => value !== undefined)}>
              {busy ? t.saving : t.save}
            </Button>
          </div>
          {notice && <p role="alert">{notice}</p>}
        </form>
      </CardContent>
    </Card>
  )
}

export function SettingsHistory({ settings, t, zone }: { settings: Settings; t: Labels; zone?: string }) {
  if (!settings.revisions.length) return null
  return (
    <Card>
      <CardHeader><CardTitle>{t.settingsHistory}</CardTitle></CardHeader>
      <CardContent><ul className="record-list">
        {settings.revisions.map((revision) => <li key={revision.id}>
          <div>
            <strong>{revision.fields.map((field) => {
              const names: Record<string, string> = {
                model: t.tts_model, enabled: t.research_enabled, engines: t.search_engines,
              }
              const value = t[field as keyof Labels]
              return names[field] ?? (typeof value === 'string' ? value : field)
            }).join(', ')}</strong>
            <small>{timestamp(revision.saved_at, zone)}{revision.completed_at ? ' → ' + timestamp(revision.completed_at, zone) : ''}</small>
          </div>
          <Status value={revision.state} t={t} />
        </li>)}
      </ul></CardContent>
    </Card>
  )
}
