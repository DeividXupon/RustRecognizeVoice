import { useCallback, useState, type FormEvent, type ReactNode } from 'react'
import { AudioLines, Brain, ExternalLink, KeyRound, LockKeyhole, MessagesSquare, Mic, Volume2 } from 'lucide-react'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from './ui/card'
import { Input } from './ui/input'
import { Button } from './ui/button'
import { post, message, timestamp, type Field, type Settings, type Labels } from './api'

import { ModelPicker } from './model-picker'
import { Status } from './observe'
import { ProviderIcon } from './provider-icon'
import { SelectField, type ServiceLocation } from './ui/select'

type FormProps = { settings: Settings; t: Labels; reload: () => Promise<void> }
type ProviderKey = 'kilo_api_key' | 'groq_api_key' | 'openrouter_api_key'

const routerModels: Record<string, Field> = {
  gemini: 'router_model',
  kilo: 'kilo_router_model',
  groq: 'groq_router_model',
  openrouter: 'openrouter_router_model',
}
const routerModelFields = Object.values(routerModels)
const serviceLocations = new Map<string, ServiceLocation>([
  ['piper', 'local'], ['sherpa_onnx', 'local'], ['uncloseai', 'local'],
  ['elevenlabs', 'cloud'], ['google', 'cloud'], ['gemini', 'cloud'],
  ['groq', 'remote'], ['kilo', 'remote'], ['openrouter', 'remote'],
])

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
    Partial<Record<Field | 'api_key' | 'tts_provider' | ProviderKey, string>>
  >({})
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [kiloAvailability, setKiloAvailability] = useState(() => new Map<string, boolean>())
  const rememberKiloAvailability = useCallback((id: string, free: boolean) => {
    setKiloAvailability((current) => current.get(id) === free ? current : new Map(current).set(id, free))
  }, [])
  const sections: Record<typeof area, Field[]> = {
    services: [],
    google: ['project_id'],
    websearch: ['research_enabled', 'search_engines', 'searxng_url'],
    prefs: ['ui_language', 'speech_language', 'timezone', 'holiday_region', 'weather_location', 'units',
      'conversation_initial_minutes', 'conversation_extension_minutes'],
  }
  const writer = draft.llm ?? settings.values.llm
  const kiloSelected = writer === 'kilo'
  const router = draft.router ?? settings.values.router
  const routerModel = routerModels[router] ?? 'router_model'
  const usesKilo = kiloSelected || router === 'kilo'
  const savedTtsProvider = settings.values.tts_provider ?? settings.tts_provider ?? 'elevenlabs'
  const ttsProvider = draft.tts_provider ?? savedTtsProvider
  const usesPiper = ttsProvider === 'piper'
  const voiceSelection = usesPiper ? 'piper' : (draft.tts_model ?? settings.values.tts_model)
  const ttsProviderLocked = settings.locked.includes('tts_provider')
  const needsElevenLabs = ttsProvider === 'elevenlabs'
    || (draft.stt ?? settings.values.stt) === 'elevenlabs'
    || (draft.speaker_identification ?? settings.values.speaker_identification) === 'elevenlabs'
  const needsKiloKey = (kiloSelected && !kiloIsFree(draft.kilo_model ?? settings.values.kilo_model))
    || (router === 'kilo' && !kiloIsFree(draft.kilo_router_model ?? settings.values.kilo_router_model))

  function kiloIsFree(model: string) {
    return kiloAvailability.get(model) ?? (model === 'kilo-auto/free' || model.endsWith(':free'))
  }

  function locationTag(provider: string) {
    const tone = serviceLocations.get(provider)
    return tone ? { tone, label: t.serviceLocations[tone] } : undefined
  }

  function selectVoice(value: string) {
    setDraft((current) => value === 'piper'
      ? { ...current, tts_provider: 'piper' }
      : { ...current, tts_provider: 'elevenlabs', tts_model: value })
  }
  const options: Partial<Record<Field, [string, string, string?][]>> = {
    ui_language: [
      ['en', 'English'],
      ['pt-BR', 'Português do Brasil'],
    ],
    stt: [
      ['elevenlabs', 'ElevenLabs'],
      ['google', 'Google'],
      ['uncloseai', 'UncloseAI (Parakeet V3)'],
    ],
    llm: [['gemini', 'Gemini'], ['kilo', 'Kilo Gateway']],
    router: [['gemini', 'Gemini'], ['kilo', 'Kilo Gateway'], ['groq', 'Groq'], ['openrouter', 'OpenRouter']],
    speaker_identification: [
      ['elevenlabs', 'ElevenLabs'],
      ['sherpa_onnx', 'Sherpa-ONNX · CAM++ INT8'],
      ['none', t.disabled],
    ],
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
  const changed = Object.fromEntries(
    Object.entries(draft).filter(([key, value]) => {
      if (value === undefined) return false
      if (key === 'kilo_api_key') return usesKilo
      if (key === 'groq_api_key') return router === 'groq'
      if (key === 'openrouter_api_key') return router === 'openrouter'
      if (key === 'kilo_model' && !kiloSelected) return false
      if (key === 'gemini_model' && kiloSelected) return false
      if (routerModelFields.includes(key as Field) && key !== routerModel) return false
      if (key === 'tts_provider') return savedTtsProvider !== value
      if (usesPiper && (key === 'tts_model' || key === 'voice_id')) return false
      if (key === 'api_key') return needsElevenLabs && Boolean(value)
      return settings.values[key as Field] !== value
    }),
  )
  const dirty = Object.keys(changed).length > 0

  async function save(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    setNotice('')
    try {
      if (dirty) await post('settings', changed)
      setDraft({})
      await reload()
    } catch (error) {
      setNotice(message(error, t))
    } finally {
      setBusy(false)
    }
  }

  function field(key: Field) {
    const id = 'setting-' + key
    const value = draft[key] ?? settings.values[key] ?? ''
    const locked = settings.locked.includes(key)
    const intentModel = routerModelFields.includes(key)
    const writerModel = key === 'kilo_model' || key === 'gemini_model'
    const provider = intentModel ? router : writer
    const otherModel = intentModel ? 'gemini_model' : 'router_model'
    const disabled = locked || busy
    const onChange = (next: string) => setDraft((current) => ({ ...current, [key]: next }))
    const showKiloLimit = (key === 'router' || key === 'llm') && value === 'kilo'
    const providerSelect = key === 'router' || key === 'llm' || key === 'stt' || key === 'speaker_identification'
    const props = {
      id,
      'aria-describedby': showKiloLimit ? 'kilo-free-limit' : undefined,
      value,
      disabled,
      onChange: (event: React.ChangeEvent<HTMLInputElement>) => onChange(event.target.value),
    }
    return (
      <div className="setting-field" key={key}>
        <label htmlFor={id}>{t[key]}</label>
        {options[key] ? (
          <SelectField id={id} label={t[key]} description={props['aria-describedby']} value={value} disabled={disabled}
            options={options[key].map(([value, label, detail]) => ({
              value, label, detail,
              icon: providerSelect && <ProviderIcon brand={value} />,
              tag: providerSelect ? locationTag(value) : undefined,
            }))} onChange={onChange} />
        ) : intentModel || writerModel ? (
          <ModelPicker id={id} provider={provider} capability={intentModel ? 'intent' : 'writer'}
            language={settings.values.ui_language} value={value} disabled={disabled} onChange={onChange} t={t}
            credentialsConfigured={provider === 'groq' && settings.groq_key_configured}
            onAvailability={provider === 'kilo' ? rememberKiloAvailability : undefined}
            excluded={router === 'gemini' && writer === 'gemini' ? (draft[otherModel] ?? settings.values[otherModel]) : undefined} />
        ) : (
          <Input
            {...props}
            spellCheck={false}
            maxLength={256}
            placeholder={key === 'searxng_url' ? t.managedSearxng : undefined}
          />
        )}
        {key === 'stt' && value === 'uncloseai' && <small>{t.parakeetHint}</small>}
        {key === 'speaker_identification' && value === 'sherpa_onnx' && <small>{t.sherpaHint}</small>}
        {locked ? <small><LockKeyhole size={12} /> {t.locked}</small>
          : key === 'timezone' && <small>{t.timeHint}</small>}
      </div>
    )
  }

  function credential(key: 'api_key' | ProviderKey, configured: boolean, required: boolean) {
    const id = 'setting-' + key
    const locked = settings.locked.includes(key)
    return (
      <div className="setting-field">
        <div className="credential-label">
          <label htmlFor={id}>{t[key]}</label>
          <div className="credential-tags">
            <span className={'status-pill credential-requirement ' + (required ? 'is-required' : '')}>
              {required ? t.credentialRequired : t.credentialOptional}
            </span>
            <span className={'status-pill ' + (configured ? 'success' : 'neutral')}>
              {configured ? t.configured : t.missing}
            </span>
          </div>
        </div>
        <Input
          id={id}
          type="password"
          autoComplete="new-password"
          maxLength={4096}
          disabled={busy || locked}
          value={draft[key] ?? ''}
          onChange={(event) => setDraft({
            ...draft, [key]: event.target.value || undefined,
          })}
        />
        {locked ? <small><LockKeyhole size={12} /> {t.locked}</small>
          : key === 'kilo_api_key' ? <small>{required ? t.kiloPaidKeyHint : t.kiloKeyHint}</small>
          : configured ? <small>{t.replace}</small>
          : key !== 'api_key' && <small>{t.apiKeyRequired}</small>}
        {key !== 'api_key' && draft[key] === '' && <small>{t.keyRemovalPending}</small>}
      </div>
    )
  }

  function providerCredential(key: ProviderKey, configured: boolean, required = true) {
    return (
      <div className="fields service-field-group" key={key}>
        {credential(key, configured, required)}
        {configured && !settings.locked.includes(key) && (
          <Button
            type="button"
            className="w-fit"
            variant="outline"
            disabled={busy}
            onClick={() => setDraft({ ...draft, [key]: draft[key] === '' ? undefined : '' })}
          >
            {draft[key] === '' ? t.cancel : t.removeSavedKey}
          </Button>
        )}
      </div>
    )
  }

  const controls = (
    <div className={area === 'services' ? 'service-actions' + (dirty ? ' service-actions-pending' : '') : 'actions'}>
      {notice && <p role="alert">{notice}</p>}
      <div className="actions">
        {area === 'services' && dirty && (
          <Button type="button" variant="outline" disabled={busy} onClick={() => { setDraft({}); setNotice('') }}>
            {t.discardChanges}
          </Button>
        )}
        <Button disabled={busy || !dirty}>{busy ? t.saving : t.save}</Button>
      </div>
    </div>
  )

  if (area !== 'services') return (
    <Card><CardContent>
      <form onSubmit={save} className="fields">
        {sections[area].map(field)}
        {controls}
      </form>
    </CardContent></Card>
  )

  const kiloDetails = <>
    <small id="kilo-free-limit">{t.kiloFreeLimit}</small>
    <a className="auth-link" href="https://kilo.ai/models" target="_blank" rel="noopener noreferrer">
      {t.kiloModels} <ExternalLink size={15} />
    </a>
  </>

  return (
    <form className="fields service-settings" onSubmit={save}>
      <div className="service-grid">
        <div className="stack">
          <ServiceCard title={t.voiceInput} description={t.voiceInputHint} icon={<Mic size={18} />}>
            {field('stt')}
            {field('speaker_identification')}
          </ServiceCard>
          <ServiceCard title={t.voiceOutput} description={t.voiceOutputHint} icon={<Volume2 size={18} />}>
            <div className="setting-field">
              <label htmlFor="setting-tts_model">{t.tts_model}</label>
              <SelectField id="setting-tts_model" label={t.tts_model} value={voiceSelection}
                description={usesPiper ? 'piper-voice-hint' : undefined}
                disabled={busy || (ttsProviderLocked && usesPiper)} onChange={selectVoice}
                options={[
                  {value: 'eleven_v3', label: 'Eleven v3', detail: t.elevenV3Languages, icon: <ProviderIcon brand="elevenlabs" />, tag: locationTag('elevenlabs')},
                  {value: 'eleven_v4', label: 'Eleven v4', detail: t.elevenV4Languages, icon: <ProviderIcon brand="elevenlabs" />, tag: locationTag('elevenlabs')},
                  {value: 'piper', label: 'Piper', icon: <AudioLines size={16} aria-hidden="true" />, tag: locationTag('piper'), disabled: ttsProviderLocked && !usesPiper},
                ]} />
              {usesPiper && <small id="piper-voice-hint">{t.piperVoiceHint}</small>}
              {ttsProviderLocked && <small><LockKeyhole size={12} /> {t.locked}</small>}
            </div>
            {!usesPiper && field('voice_id')}
            {field('windows_output_device')}
          </ServiceCard>
          <ServiceCard title={t.intentService} description={t.intentServiceHint} icon={<Brain size={18} />}>
            {field('router')}
            {field(routerModel)}
            {router === 'kilo' && kiloDetails}
          </ServiceCard>
          <ServiceCard title={t.replyService} description={t.replyServiceHint} icon={<MessagesSquare size={18} />}>
            {field('llm')}
            {field(kiloSelected ? 'kilo_model' : 'gemini_model')}
            {kiloSelected && router !== 'kilo' && kiloDetails}
          </ServiceCard>
        </div>
        <aside className="service-credentials">
          <ServiceCard title={t.serviceCredentials} description={t.serviceCredentialsHint} icon={<KeyRound size={18} />}>
            {needsElevenLabs && credential('api_key', settings.key_configured, true)}
            {usesKilo && providerCredential('kilo_api_key', settings.kilo_key_configured, needsKiloKey)}
            {router === 'groq' && providerCredential('groq_api_key', settings.groq_key_configured)}
            {router === 'openrouter' && providerCredential('openrouter_api_key', settings.openrouter_key_configured)}
            {!needsElevenLabs && !usesKilo && router !== 'groq' && router !== 'openrouter' && <small>{t.noServiceCredentials}</small>}
          </ServiceCard>
        </aside>
      </div>
      {controls}
    </form>
  )
}

function ServiceCard({ title, description, icon, children }: {
  title: string
  description: string
  icon: ReactNode
  children: ReactNode
}) {
  return (
    <Card className="service-card">
      <CardHeader className="service-card-heading">
        <span className="service-card-icon" aria-hidden="true">{icon}</span>
        <div>
          <CardTitle><h2>{title}</h2></CardTitle>
          <CardDescription>{description}</CardDescription>
        </div>
      </CardHeader>
      <CardContent className="fields">{children}</CardContent>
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
