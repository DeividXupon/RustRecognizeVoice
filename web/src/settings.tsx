import { useCallback, useState, type FormEvent, type ReactNode } from 'react'
import { AudioLines, Brain, ChevronDown, ChevronRight, Globe, History, KeyRound, LockKeyhole, MessagesSquare, Mic, Trash2, Undo2, UserRound, Volume2 } from 'lucide-react'
import { Card, CardContent, CardHeader, CardTitle } from './ui/card'
import { Input } from './ui/input'
import { FieldHelp } from './ui/field-help'
import { Button } from './ui/button'
import { post, message, timestamp, type Capability, type FallbackKey, type Field, type Settings, type Labels } from './api'

import { FallbackOrder, backupsAfterPrimaryChange, type FallbackProps } from './fallback-order'
import { ProjectLink } from './project-link'
import { Preferences, type FieldPresentation } from './preferences'
import { GoogleProjectPicker } from './google-project-picker'
import { ModelPicker } from './model-picker'
import { Status } from './observe'
import { ProviderIcon } from './provider-icon'
import { SelectField, type ServiceLocation } from './ui/select'

export type SettingsFormProps = { settings: Settings; t: Labels; reload: () => Promise<void> }
type ProviderKey = 'kilo_api_key' | 'groq_api_key' | 'openrouter_api_key' | 'exa_api_key' | 'openai_api_key' | 'anthropic_api_key'

const routerModels: Record<string, Field> = {
  gemini: 'router_model',
  kilo: 'kilo_router_model',
  groq: 'groq_router_model',
  claude: 'claude_router_model',
  openai: 'openai_router_model',
  openrouter: 'openrouter_router_model',
}
const writerModels: Record<string, Field> = { gemini: 'gemini_model', kilo: 'kilo_model', openai: 'openai_model', claude: 'claude_model' }
const routerModelFields = Object.values(routerModels)
const searchEngines: FallbackProps['providers'] = [['ddgs', 'DDGS'], ['searxng', 'SearXNG'], ['exa', 'Exa'], ['openai', 'OpenAI'], ['claude', 'Claude']]
const legacyExaModels = new Set(['instant', 'fast', 'deep-reasoning'])
const serviceLocations = new Map<string, ServiceLocation>([
  ['piper', 'local'], ['sherpa_onnx', 'local'], ['uncloseai', 'local'],
  ['elevenlabs', 'cloud'], ['google', 'cloud'], ['openai', 'cloud'], ['claude', 'cloud'], ['gemini', 'cloud'],
  ['groq', 'remote'], ['kilo', 'remote'], ['openrouter', 'remote'],
])

export function SettingsForm({
  area,
  settings,
  reload,
  t,
  googleAccountRevision,
}: SettingsFormProps & { area: 'services' | 'prefs' | 'google'; googleAccountRevision?: number }) {
  const [draft, setDraft] = useState<
    Partial<Record<Field | FallbackKey | 'api_key' | 'tts_provider' | ProviderKey, string>>
  >({})
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [kiloAvailability, setKiloAvailability] = useState(() => new Map<string, boolean>())
  const rememberKiloAvailability = useCallback((id: string, free: boolean) => {
    setKiloAvailability((current) => current.get(id) === free ? current : new Map(current).set(id, free))
  }, [])
  const writer = draft.llm ?? settings.values.llm
  const router = draft.router ?? settings.values.router
  const routerModel = routerModels[router] ?? 'router_model'
  const engineOrder = (draft.search_engines ?? settings.values.search_engines).split(',')
  const [primaryEngine, ...backupEngines] = engineOrder
  const usesExa = engineOrder.includes('exa')
  const exaModel = draft.exa_model ?? settings.values.exa_model
  function setEngineOrder(primary: string, backups: string[]) {
    setDraft(current => ({ ...current, search_engines: [primary, ...backups].join(',') }))
  }

  const savedTtsProvider = settings.values.tts_provider ?? settings.tts_provider ?? 'elevenlabs'
  const ttsProvider = draft.tts_provider ?? savedTtsProvider
  const usesElevenVoice = ttsProvider === 'elevenlabs'
  const voiceSelection = usesElevenVoice ? (draft.tts_model ?? settings.values.tts_model) : ttsProvider
  const ttsProviderLocked = settings.locked.includes('tts_provider')
  const primary = { stt: draft.stt ?? settings.values.stt, speaker_identification: draft.speaker_identification ?? settings.values.speaker_identification, tts: ttsProvider, llm: writer, router }
  function reserves(cap: Capability) {
    const key = `${cap}_fallbacks` as const
    return (draft[key] ?? settings.values[key] ?? '').split(',').filter(name => name && name !== primary[cap])
  }
  function selectedProviders(cap: Capability) {
    return primary[cap] === 'none' ? [] : [primary[cap], ...reserves(cap)]
  }
  function uses(cap: Capability, name: string) {
    return selectedProviders(cap).includes(name)
  }
  function providerNotes(cap: Capability, hints: Partial<Record<string, string>>) {
    return selectedProviders(cap).flatMap(name => hints[name] ?? [])
  }
  const usesClaude = engineOrder.includes('claude') || uses('router', 'claude') || uses('llm', 'claude')
  const usesOpenAI = engineOrder.includes('openai') || uses('tts', 'openai') || uses('stt', 'openai') || uses('router', 'openai') || uses('llm', 'openai')
  const needsElevenLabs = uses('tts', 'elevenlabs') || uses('stt', 'elevenlabs') || uses('speaker_identification', 'elevenlabs')
  const usesGroq = uses('stt', 'groq') || uses('router', 'groq')
  const usesKilo = uses('llm', 'kilo') || uses('router', 'kilo')
  const needsKiloKey = (uses('llm', 'kilo') && !kiloIsFree(draft.kilo_model ?? settings.values.kilo_model))
    || (uses('router', 'kilo') && !kiloIsFree(draft.kilo_router_model ?? settings.values.kilo_router_model))

  function primaryEdit(cap: Capability, next: string) {
    const current = reserves(cap)
    const key = `${cap}_fallbacks` as const
    if (next === 'none') return { [key]: '' }
    if (!current.includes(next)) return {}
    return { [key]: backupsAfterPrimaryChange(primary[cap], current, next).join(',') }
  }

  function kiloIsFree(model: string) {
    return kiloAvailability.get(model) ?? (model === 'kilo-auto/free' || model.endsWith(':free'))
  }

  function locationTag(provider: string) {
    const tone = serviceLocations.get(provider)
    return tone ? { tone, label: t.serviceLocations[tone] } : undefined
  }

  function selectVoice(value: string) {
    const provider = ['piper', 'openai'].includes(value) ? value : 'elevenlabs'
    setDraft(current => ({ ...current, ...primaryEdit('tts', provider), tts_provider: provider,
      ...(provider === 'elevenlabs' && { tts_model: value }) }))
  }
  const savedPiperVoice = settings.values.piper_voice
  const piperVoices = settings.piper_voices.some(([id]) => id === savedPiperVoice)
    ? settings.piper_voices : [...settings.piper_voices, [savedPiperVoice, savedPiperVoice] as [string, string]]
  const options: Partial<Record<Field, [string, string, string?][]>> = {
    piper_voice: piperVoices,
    ui_language: [
      ['en', 'English'],
      ['pt-BR', 'Português do Brasil'],
    ],
    stt: [
      ['elevenlabs', 'ElevenLabs'],
      ['google', 'Google'],
      ['groq', 'Groq'],
      ['openai', 'OpenAI'],
      ['uncloseai', 'UncloseAI (Parakeet V3)'],
    ],
    llm: [['gemini', 'Gemini'], ['kilo', 'Kilo Gateway'], ['openai', 'OpenAI'], ['claude', 'Claude']],
    router: [['gemini', 'Gemini'], ['kilo', 'Kilo Gateway'], ['groq', 'Groq'], ['openrouter', 'OpenRouter'], ['openai', 'OpenAI'], ['claude', 'Claude']],
    speaker_identification: [
      ['elevenlabs', 'ElevenLabs'],
      ['sherpa_onnx', 'Sherpa-ONNX · CAM++ INT8'],
      ['none', t.disabled],
    ],
    tts_model: [['eleven_v3', 'Eleven v3'], ['eleven_v4', 'Eleven v4']],
    openai_stt_model: [['gpt-transcribe', 'GPT Transcribe'], ['gpt-4o-mini-transcribe', 'GPT-4o mini Transcribe']],
    openai_tts_model: [['gpt-realtime-2.1-mini', 'GPT Realtime 2.1 mini'], ['gpt-4o-mini-tts', 'GPT-4o mini TTS']],
    openai_voice: ['marin', 'cedar', 'alloy', 'ash', 'coral', 'echo', 'sage', 'shimmer', 'verse'].map(id => [id, id]),
    research_enabled: [['false', t.disabled], ['true', t.enabled]],
    exa_model: settings.exa_models.map(([id, name]) => [id, name, legacyExaModels.has(id) ? t.legacySearchMode : undefined]),
    units: [
      ['metric', t.metric],
      ['imperial', t.imperial],
    ],
  }
  const changed = Object.fromEntries(
    Object.entries(draft).filter(([key, value]) => {
      if (value === undefined) return false
      if (key === 'kilo_api_key') return usesKilo
      if (key === 'groq_api_key') return usesGroq
      if (key === 'anthropic_api_key') return usesClaude
      if (key === 'claude_model' && !uses('llm', 'claude')) return false
      if (key === 'claude_search_model' && !engineOrder.includes('claude')) return false
      if (key === 'openai_api_key') return usesOpenAI
      if (key === 'openai_model' && !uses('llm', 'openai')) return false
      if (key === 'openai_stt_model' && !uses('stt', 'openai')) return false
      if ((key === 'openai_tts_model' || key === 'openai_voice') && !uses('tts', 'openai')) return false
      if (key === 'openai_search_model' && !engineOrder.includes('openai')) return false
      if (key === 'exa_api_key') return usesExa
      if (key === 'exa_model' && !usesExa) return false
      if (key === 'openrouter_api_key') return uses('router', 'openrouter')
      if (key === 'kilo_model' && !uses('llm', 'kilo')) return false
      if (key === 'gemini_model' && !uses('llm', 'gemini')) return false
      if (routerModelFields.includes(key as Field) && !Object.entries(routerModels).some(([name, model]) => model === key && uses('router', name))) return false
      if (key === 'tts_provider') return savedTtsProvider !== value
      if (key === 'piper_voice' && !uses('tts', 'piper')) return false
      if (key === 'searxng_url' && !engineOrder.includes('searxng')) return false
      if (!uses('tts', 'elevenlabs') && (key === 'tts_model' || key === 'voice_id')) return false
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

  function fallback(cap: Capability, title: string) {
    const key = `${cap}_fallbacks` as const
    function model(name: string) {
      if (cap === 'router' || cap === 'llm') {
        const field = cap === 'router' ? routerModels[name] : writerModels[name]
        return draft[field] ?? settings.values[field]
      }
      if (name === 'openai' && (cap === 'stt' || cap === 'tts')) {
        const key = cap === 'stt' ? 'openai_stt_model' : 'openai_tts_model'
        return draft[key] ?? settings.values[key]
      }
      if (cap === 'tts') return name === 'piper' ? draft.piper_voice ?? savedPiperVoice : draft.tts_model ?? settings.values.tts_model
      if (cap === 'speaker_identification') return name === 'elevenlabs' ? 'Scribe v2' : 'CAM++ INT8'
      return { elevenlabs: 'Scribe v3 Live', google: 'latest_long', groq: 'whisper-large-v3', uncloseai: 'Parakeet TDT 0.6B v3' }[name]
    }
    function costLabel(name: string, id: string) {
      if (cap === 'stt' && name === 'groq') return t.freeTier
      if (serviceLocations.get(name) === 'local' || (name === 'kilo' && kiloIsFree(id)) || (name === 'openrouter' && id.endsWith(':free'))) return t.modelCatalogFree
    }
    const primaryName = primary[cap]
    if (primaryName === 'none') return
    const providers: FallbackProps['providers'] = cap === 'tts'
      ? [['elevenlabs', 'ElevenLabs'], ['piper', 'Piper'], ['openai', 'OpenAI']] : options[cap] ?? []
    const selected = reserves(cap)
    return <FallbackOrder t={t} title={title} primary={primaryName} selected={selected} busy={busy}
      providers={providers}
      model={model} costLabel={costLabel}
      location={locationTag} onChange={names => setDraft(current => ({ ...current, [key]: names.join(',') }))}
      settings={name => cap === 'router' ? field(routerModels[name], { provider: name })
        : cap === 'llm' ? field(writerModels[name], { provider: name })
        : cap === 'stt' && name === 'openai' ? field('openai_stt_model')
        : cap === 'tts' && name === 'openai' ? <>{field('openai_tts_model')}{field('openai_voice')}</>
        : cap === 'tts' && name === 'piper' ? field('piper_voice')
        : cap === 'tts' && name === 'elevenlabs' ? <>{field('tts_model')}{field('voice_id')}</> : null} />
  }

  function providerModelRow(provider: 'router' | 'llm', model: Field) {
    return <div className="provider-model-row">
      {field(provider, { label: t.providerLabel })}
      {field(model, { label: t.modelLabel })}
    </div>
  }

  function field(key: Field, display: FieldPresentation & { provider?: string } = {}) {
    const id = 'setting-' + key
    const value = draft[key] ?? settings.values[key] ?? ''
    const locked = settings.locked.includes(key)
    const intentModel = routerModelFields.includes(key)
    const writerModel = Object.values(writerModels).includes(key)
    const searchModel = key === 'openai_search_model' || key === 'claude_search_model'
    const provider = display.provider ?? (intentModel ? router : writer)
    const label = display.label ?? t[key]
    const hideLabel = !display.label && (intentModel || writerModel || key === 'tts_model')
    const otherModel = intentModel ? 'gemini_model' : 'router_model'
    const disabled = locked || busy
    const onChange = (next: string) => setDraft((current) => ({ ...current, ...(providerSelect ? primaryEdit(key as Capability, next) : {}), [key]: next }))
    const providerSelect = key === 'router' || key === 'llm' || key === 'stt' || key === 'speaker_identification'
    const providerTag = display.label && providerSelect ? locationTag(value) : undefined
    const description = [display.hint && id + '-hint', display.unit && id + '-unit', locked && id + '-lock'].filter(Boolean).join(' ') || undefined
    const props = {
      id,
      'aria-describedby': description,
      value,
      disabled,
      onChange: ({ currentTarget }: React.ChangeEvent<HTMLInputElement>) => {
        const integer = currentTarget.type === 'number' && Number.isInteger(currentTarget.valueAsNumber)
        onChange(integer ? String(currentTarget.valueAsNumber) : currentTarget.value)
      },
    }
    const input = <Input {...props} spellCheck={false} maxLength={256}
      placeholder={key === 'searxng_url' ? t.managedSearxng : undefined} {...display.input}
      required={display.input?.required && draft[key] !== undefined && draft[key] !== settings.values[key]} />
    return (
      <div className="setting-field" key={key}>
        <label className={hideLabel ? 'sr-only' : undefined} htmlFor={id}>{label}</label>
        {key === 'project_id' && settings.google_configured && !locked ? (
          <GoogleProjectPicker key={googleAccountRevision} id={id} value={value} disabled={disabled}
            description={description} onChange={onChange} t={t} />
        ) : options[key] ? (
          <SelectField id={id} label={label} description={description} value={value} disabled={disabled}
            options={options[key].map(([value, label, detail]) => ({
              value, label, detail,
              icon: providerSelect && <ProviderIcon brand={value} />,
              tag: providerSelect ? locationTag(value) : undefined,
            }))} onChange={onChange} />
        ) : intentModel || writerModel || searchModel ? (
          <ModelPicker id={id} provider={provider} capability={intentModel ? 'intent' : 'writer'}
            language={settings.values.ui_language} value={value} disabled={disabled} onChange={onChange} t={t}
            credentialsConfigured={provider === 'groq' && settings.groq_key_configured}
            onAvailability={provider === 'kilo' ? rememberKiloAvailability : undefined}
            excluded={provider === 'gemini' && uses('router', 'gemini') && uses('llm', 'gemini') ? (draft[otherModel] ?? settings.values[otherModel]) : undefined} />
        ) : display.unit ? (
          <div className="preferences-duration">{input}<span id={id + '-unit'}>{display.unit}</span></div>
        ) : input}
        {display.hint && <p className="preferences-hint" id={id + '-hint'}>{display.hint}</p>}
        {(key === 'stt' || key === 'speaker_identification') && <ProjectLink service={key} provider={value} t={t} />}
        {(key === 'router' || key === 'llm') && <div className="provider-field-tags">
          <ProjectLink service={key} provider={value} t={t} />
          {providerTag && <span className="provider-field-tag picker-option-tag" data-tone={providerTag.tone}>{providerTag.label}</span>}
        </div>}
        {locked && <small id={id + '-lock'}><LockKeyhole size={12} /> {t.locked}</small>}
      </div>
    )
  }

  function searchSettings(name: string) {
    if (name === 'claude') return field('claude_search_model', { provider: 'claude' })
    if (name === 'openai') return field('openai_search_model', { provider: 'openai' })
    if (name === 'exa') return field('exa_model')
    if (name === 'searxng') return field('searxng_url')
    return null
  }

  function credential(key: 'api_key' | ProviderKey, configured: boolean, required = true) {
    const id = 'setting-' + key
    const locked = settings.locked.includes(key)
    const removable = key !== 'api_key' && configured && !locked
    const removing = removable && draft[key] === ''
    return (
      <div className="setting-field service-field-group">
        <div className="credential-label">
          <label id={id + '-label'} htmlFor={id}>{t[key]}</label>
          {removable && (
            <Button type="button" variant={removing ? 'ghost' : 'destructive'} size="sm"
              className="credential-action" disabled={busy} aria-describedby={id + '-label'}
              onClick={() => setDraft(current => ({ ...current, [key]: current[key] === '' ? undefined : '' }))}>
              {removing ? <Undo2 className="size-3.5" aria-hidden="true" /> : <Trash2 className="size-3.5" aria-hidden="true" />}
              {removing ? t.cancel : t.removeSavedKey}
            </Button>
          )}
        </div>
        <div className="credential-tags">
          <span className={'status-pill credential-requirement ' + (required ? 'is-required' : '')}>
            {required ? t.credentialRequired : t.credentialOptional}
          </span>
          <span className={'status-pill ' + (configured ? 'success' : 'neutral')}>
            {configured ? t.configured : t.missing}
          </span>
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
        {locked && <small><LockKeyhole size={12} /> {t.locked}</small>}
        {removing && <small>{t.keyRemovalPending}</small>}
      </div>
    )
  }

  const controls = (
    <div className={area === 'prefs' ? 'preferences-actions' : area === 'services' ? 'service-actions' + (dirty ? ' service-actions-pending' : '') : 'actions'}
      data-pending={dirty || undefined}>
      {area === 'prefs' && <p role="status">{dirty ? t.preferencesUnsaved : ''}</p>}
      {notice && <p role="alert">{notice}</p>}
      <div className="actions">
        {dirty && (
          <Button type="button" variant="outline" disabled={busy} onClick={() => { setDraft({}); setNotice('') }}>
            {t.discardChanges}
          </Button>
        )}
        <Button disabled={busy || !dirty}>{busy ? t.saving : t.save}</Button>
      </div>
    </div>
  )

  if (area === 'prefs') return <Preferences t={t} field={field} controls={controls} save={save} />

  if (area === 'google') return <form className="google-project-form" onSubmit={save}>
    {field('project_id', { label: t.googleProjectId, input: { placeholder: t.googleProjectExample } })}
    {controls}
  </form>

  const credentialNotes: string[] = []
  function keyNote(key: 'api_key' | ProviderKey, note: string) {
    if (!settings.locked.includes(key)) credentialNotes.push(t[key] + ' · ' + note)
  }
  if (needsElevenLabs && settings.key_configured) keyNote('api_key', t.replace)
  if (usesKilo) keyNote('kilo_api_key', needsKiloKey ? t.kiloPaidKeyHint : t.kiloKeyHint)
  if (usesGroq) keyNote('groq_api_key', settings.groq_key_configured ? t.replace : t.apiKeyRequired)
  if (usesClaude) keyNote('anthropic_api_key', settings.anthropic_key_configured ? t.replace : t.apiKeyRequired)
  if (usesOpenAI) keyNote('openai_api_key', settings.openai_key_configured ? t.replace : t.apiKeyRequired)
  if (usesExa) keyNote('exa_api_key', settings.exa_key_configured ? t.replace : t.apiKeyRequired)
  if (uses('router', 'openrouter')) keyNote('openrouter_api_key', settings.openrouter_key_configured ? t.replace : t.apiKeyRequired)

  return (
    <form className="fields service-settings" onSubmit={save}>
      <div className="service-grid">
        <div className="service-groups">
          <section className="service-section" aria-labelledby="services-audio">
            <h2 id="services-audio">{t.serviceGroups.audio}</h2>
            <ServiceCard cascade={fallback('stt', t.voiceInput)} title={t.voiceInput} helpLabel={t.labels.info} notes={providerNotes('stt', { groq: t.groqSpeechHint, uncloseai: t.parakeetHint })} description={t.voiceInputHint} icon={<Mic size={18} />}>
              {field('stt')}
              {primary.stt === 'openai' && field('openai_stt_model')}
            </ServiceCard>
            <ServiceCard cascade={fallback('tts', t.voiceOutput)} title={t.voiceOutput} helpLabel={t.labels.info} notes={providerNotes('tts', { piper: t.piperVoiceHint })} description={t.voiceOutputHint} icon={<Volume2 size={18} />}>
              <div className="setting-field">
                <label className="sr-only" htmlFor="setting-voice-selection">{t.tts_model}</label>
                <SelectField id="setting-voice-selection" label={t.tts_model} value={voiceSelection}
                  disabled={busy || (ttsProviderLocked && !usesElevenVoice)} onChange={selectVoice}
                  options={[
                    {value: 'eleven_v3', label: 'Eleven v3', detail: t.elevenV3Languages, icon: <ProviderIcon brand="elevenlabs" />, tag: locationTag('elevenlabs')},
                    {value: 'eleven_v4', label: 'Eleven v4', detail: t.elevenV4Languages, icon: <ProviderIcon brand="elevenlabs" />, tag: locationTag('elevenlabs')},
                    {value: 'openai', label: 'OpenAI', icon: <ProviderIcon brand="openai" />, tag: locationTag('openai'), disabled: ttsProviderLocked && ttsProvider !== 'openai'},
                    {value: 'piper', label: 'Piper', icon: <AudioLines size={16} aria-hidden="true" />, tag: locationTag('piper'), disabled: ttsProviderLocked && ttsProvider !== 'piper'},
                  ]} />
                <ProjectLink service="tts" provider={ttsProvider} t={t} />
                {ttsProviderLocked && <small><LockKeyhole size={12} /> {t.locked}</small>}
              </div>
              {usesElevenVoice && field('voice_id')}
              {ttsProvider === 'piper' && field('piper_voice')}
              {ttsProvider === 'openai' && <>{field('openai_tts_model')}{field('openai_voice')}</>}
              {field('windows_output_device')}
            </ServiceCard>
          </section>
          <section className="service-section" aria-labelledby="services-people">
            <h2 id="services-people">{t.serviceGroups.people}</h2>
            <ServiceCard cascade={fallback('speaker_identification', t.speakerIdentification)} title={t.speakerIdentification} helpLabel={t.labels.info} notes={providerNotes('speaker_identification', { sherpa_onnx: t.sherpaHint })} description={t.speakerIdentificationHint} icon={<UserRound size={18} />}>
              {field('speaker_identification')}
            </ServiceCard>
          </section>
          <section className="service-section" aria-labelledby="services-language">
            <h2 id="services-language">{t.serviceGroups.language}</h2>
            <ServiceCard cascade={fallback('router', t.intentService)} title={t.intentService} helpLabel={t.labels.info} notes={providerNotes('router', { kilo: t.kiloFreeLimit })} description={t.intentServiceHint} icon={<Brain size={18} />}>
              {providerModelRow('router', routerModel)}
            </ServiceCard>
            <ServiceCard cascade={fallback('llm', t.replyService)} title={t.replyService} helpLabel={t.labels.info} notes={providerNotes('llm', { kilo: t.kiloFreeLimit })} description={t.replyServiceHint} icon={<MessagesSquare size={18} />}>
              {providerModelRow('llm', writerModels[writer])}
            </ServiceCard>
          </section>
          <section className="service-section" aria-labelledby="services-tools">
            <h2 id="services-tools">{t.serviceGroups.tools}</h2>
            <ServiceCard title={t.websearch} icon={<Globe size={18} />} helpLabel={t.labels.info} description={t.websearchHint} notes={[]}
              cascade={<FallbackOrder t={t} title={t.websearch} providers={searchEngines} primary={primaryEngine} selected={backupEngines}
                busy={busy} onChange={names => setEngineOrder(primaryEngine, names)}
                model={name => {
                  if (name === 'exa') return exaModel
                  if (name === 'claude' || name === 'openai') {
                    const key = `${name}_search_model` as const
                    return draft[key] ?? settings.values[key]
                  }
                }}
                settings={searchSettings} />}>
              {field('research_enabled')}
              <div className="setting-field">
                <label htmlFor="setting-search_engines">{t.search_engines}</label>
                <SelectField id="setting-search_engines" label={t.search_engines} value={primaryEngine} disabled={busy}
                  options={searchEngines.map(([value, label]) => ({ value, label, icon: <ProviderIcon brand={value} /> }))}
                  onChange={next => setEngineOrder(next, backupsAfterPrimaryChange(primaryEngine, backupEngines, next))} />
                <ProjectLink service="research" provider={primaryEngine} t={t} />
              </div>
              {searchSettings(primaryEngine)}
            </ServiceCard>
          </section>
        </div>
        <aside className="service-credentials">
          <ServiceCard heading="h2" title={t.serviceCredentials} helpLabel={t.labels.info} notes={credentialNotes} description={t.serviceCredentialsHint} icon={<KeyRound size={18} />}>
            <Button asChild variant="outline" className="h-auto w-full flex-wrap justify-between">
              <a href="#google">
                <span className="inline-flex items-center gap-2"><ProviderIcon brand="google" />{t.google}</span>
                <span className="inline-flex items-center gap-1">
                  <span className={'status-pill ' + (settings.google_configured ? 'success' : 'neutral')}>
                    {settings.google_configured ? t.connected : t.unconnected}
                  </span>
                  <ChevronRight size={16} aria-hidden="true" />
                </span>
              </a>
            </Button>
            {needsElevenLabs && credential('api_key', settings.key_configured)}
            {usesKilo && credential('kilo_api_key', settings.kilo_key_configured, needsKiloKey)}
            {usesGroq && credential('groq_api_key', settings.groq_key_configured)}
            {usesClaude && credential('anthropic_api_key', settings.anthropic_key_configured)}
            {usesOpenAI && credential('openai_api_key', settings.openai_key_configured)}
            {usesExa && credential('exa_api_key', settings.exa_key_configured)}
            {uses('router', 'openrouter') && credential('openrouter_api_key', settings.openrouter_key_configured)}
          </ServiceCard>
        </aside>
      </div>
      {controls}
    </form>
  )
}

function ServiceCard({ heading: Heading = 'h3', title, description, icon, helpLabel, notes, cascade, children }: {
  heading?: 'h2' | 'h3'
  title: string
  description: string
  icon: ReactNode
  helpLabel: string
  notes: string[]
  cascade?: ReactNode
  children: ReactNode
}) {
  return (
    <Card className="service-card">
      <CardHeader className="service-card-heading">
        <span className="service-card-icon" aria-hidden="true">{icon}</span>
        <CardTitle className="service-card-title">
          <Heading>{title}</Heading>
          <FieldHelp label={helpLabel + ' · ' + title} notes={[description, ...notes]} />
        </CardTitle>
        <div className="service-card-tools">
          {cascade}
        </div>
      </CardHeader>
      <CardContent className="fields">{children}</CardContent>
    </Card>
  )
}

export function SettingsHistory({ settings, t, zone, collapsible }: { settings: Settings; t: Labels; zone?: string; collapsible?: boolean }) {
  if (!settings.revisions.length) return null
  const records = <ul className="record-list">
    {settings.revisions.map((revision) => <li key={revision.id}>
      <div>
        <strong>{revision.fields.map((field) => {
          const names: Record<string, string> = {
            tts_fallbacks: t.voiceOutput + ' · ' + t.fallbackOrder,
            stt_fallbacks: t.voiceInput + ' · ' + t.fallbackOrder,
            speaker_identification_fallbacks: t.speakerIdentification + ' · ' + t.fallbackOrder,
            llm_fallbacks: t.replyService + ' · ' + t.fallbackOrder,
            router_fallbacks: t.intentService + ' · ' + t.fallbackOrder,
            active_id: t.activePersonality, profiles: t.personalityProfiles,
            wake_model_id: t.activeWakeModel,
            wake_thresholds: t.wakeThreshold,
            audio_cue_profile: t.audioCueProfile, audio_cue_profiles: t.audioCues,
            model: t.tts_model, enabled: t.research_enabled, engines: t.websearch + ' · ' + t.fallbackOrder,
          }
          const value = t[field as keyof Labels]
          return names[field] ?? (typeof value === 'string' ? value : field)
        }).join(', ')}</strong>
        <small>{timestamp(revision.saved_at, zone)}{revision.completed_at ? ' → ' + timestamp(revision.completed_at, zone) : ''}</small>
      </div>
      <Status value={revision.state} t={t} />
    </li>)}
  </ul>
  if (collapsible) return <details className="settings-history">
    <summary><History size={17} aria-hidden="true" />{t.settingsHistory}<ChevronDown size={16} aria-hidden="true" /></summary>
    {records}
  </details>
  return <Card>
    <CardHeader><CardTitle>{t.settingsHistory}</CardTitle></CardHeader>
    <CardContent>{records}</CardContent>
  </Card>
}
