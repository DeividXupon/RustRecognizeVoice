import { useState, type FormEvent } from 'react'
import { ExternalLink, LockKeyhole } from 'lucide-react'
import { Card, CardContent, CardHeader, CardTitle } from './ui/card'
import { Input } from './ui/input'
import { Button } from './ui/button'
import { post, message, type Field, type Settings, type Labels } from './api'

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
}: FormProps & { area: 'services' | 'prefs' | 'google' }) {
  const [draft, setDraft] = useState<
    Partial<Record<Field | 'api_key', string>>
  >({})
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const fields: Field[] =
    area === 'services'
      ? ['stt', 'voice_id']
      : area === 'google'
        ? ['project_id']
        : [
            'ui_language',
            'speech_language',
            'timezone',
            'weather_location',
            'units',
          ]
  const options: Partial<Record<Field, [string, string][]>> = {
    ui_language: [
      ['en', 'English'],
      ['pt-BR', 'Português do Brasil'],
    ],
    stt: [
      ['elevenlabs', 'ElevenLabs'],
      ['google', 'Google'],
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
        Object.entries(draft).filter(([key, value]) =>
          key === 'api_key'
            ? Boolean(value)
            : settings.values[key as Field] !== value,
        ),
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
              <div>
                <dt>{t.writer}</dt>
                <dd>Gemini</dd>
              </div>
            </dl>
          )}
          {fields.map((key) => {
            const value = draft[key] ?? settings.values[key] ?? ''
            const props = {
              value,
              disabled: settings.locked.includes(key) || busy,
              onChange: (
                event: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>,
              ) => setDraft({ ...draft, [key]: event.target.value }),
            }
            return (
              <label key={key}>
                {t[key]}
                {options[key] ? (
                  <select {...props}>
                    {options[key].map(([v, l]) => (
                      <option value={v} key={v}>
                        {l}
                      </option>
                    ))}
                  </select>
                ) : (
                  <Input {...props} spellCheck={false} maxLength={256} />
                )}
                {settings.locked.includes(key) ? (
                  <small>
                    <LockKeyhole size={12} /> {t.locked}
                  </small>
                ) : (
                  key === 'timezone' && <small>{t.timeHint}</small>
                )}
              </label>
            )
          })}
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
            <Button disabled={busy || !Object.keys(draft).length}>
              {busy ? t.saving : t.save}
            </Button>
          </div>
          {notice && <p role="alert">{notice}</p>}
        </form>
      </CardContent>
    </Card>
  )
}
