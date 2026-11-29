import { Fragment, useState, type FormEvent } from 'react'
import { ExternalLink, LockKeyhole } from 'lucide-react'
import { Card, CardContent, CardHeader, CardTitle } from './ui/card'
import { Input } from './ui/input'
import { Button } from './ui/button'
import { post, message, timestamp, type Field, type Settings, type Labels } from './api'

import { Status } from './observe'

type FormProps = { settings: Settings; t: Labels; reload: () => Promise<void> }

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
    Partial<Record<Field | 'api_key' | 'kilo_api_key', string>>
  >({})
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const sections: Record<typeof area, Field[]> = {
    services: [
      'stt', 'voice_id', 'tts_model', 'speaker_identification', 'router',
      'router_model', 'kilo_router_model',
      'llm', 'kilo_model', 'windows_output_device',
    ],
    google: ['project_id'],
    websearch: ['research_enabled', 'search_engines', 'searxng_url'],
    prefs: ['ui_language', 'speech_language', 'timezone', 'holiday_region', 'weather_location', 'units',
      'conversation_initial_minutes', 'conversation_extension_minutes'],
  }
  const kiloSelected = (draft.llm ?? settings.values.llm) === 'kilo'
  const kiloRouterSelected = (draft.router ?? settings.values.router) === 'kilo'
  const usesKilo = kiloSelected || kiloRouterSelected
  const fields = sections[area].filter((key) => {
    if (key === 'kilo_model') return kiloSelected
    if (key === 'kilo_router_model') return kiloRouterSelected
    if (key === 'router_model') return !kiloRouterSelected
    return true
  })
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
    router: [['gemini', 'Gemini'], ['kilo', 'Kimi (Kilo Gateway)']],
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
          if (key === 'kilo_api_key') return usesKilo
          if (key === 'kilo_model' && !kiloSelected) return false
          if (key === 'kilo_router_model' && !kiloRouterSelected) return false
          if (key === 'router_model' && kiloRouterSelected) return false
          if (key === 'api_key') return Boolean(value)
          return settings.values[key as Field] !== value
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
            const isKiloModel = key === 'kilo_model' || key === 'kilo_router_model'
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
                      maxLength={isKiloModel ? 128 : 256}
                      required={isKiloModel}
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
          {area === 'services' && usesKilo && (
            <div className="fields">
              <label>
                {t.kilo_api_key}
                <span className="field-status">
                  {settings.kilo_key_configured ? t.configured : t.missing}
                </span>
                <Input
                  type="password"
                  autoComplete="new-password"
                  maxLength={4096}
                  disabled={busy || settings.locked.includes('kilo_api_key')}
                  value={draft.kilo_api_key ?? ''}
                  onChange={(event) =>
                    setDraft({ ...draft, kilo_api_key: event.target.value || undefined })
                  }
                />
                <small>{t.kiloKeyHint}</small>
                {settings.locked.includes('kilo_api_key') && <small>{t.locked}</small>}
                {draft.kilo_api_key === '' && <small>{t.kiloKeyRemovalPending}</small>}
              </label>
              {settings.kilo_key_configured && !settings.locked.includes('kilo_api_key') && (
                <div>
                  <Button
                    type="button"
                    variant="outline"
                    disabled={busy}
                    onClick={() => setDraft({
                      ...draft, kilo_api_key: draft.kilo_api_key === '' ? undefined : '',
                    })}
                  >
                    {draft.kilo_api_key === '' ? t.cancel : t.kiloRemoveKey}
                  </Button>
                </div>
              )}
            </div>
          )}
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
