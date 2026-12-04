import { useEffect, useRef, useState } from 'react'
import { Copy, Pencil, Play, Plus, Square, Trash2 } from 'lucide-react'
import { CueEditor, type CueEdit } from './audio-cue-editor'
import { message, post, read, type Labels } from './api'
import { QueryState, useQuery } from './observe'
import { Button } from './ui/button'
import { Card, CardContent } from './ui/card'
import { SelectField } from './ui/select'
import { FieldHelp } from './ui/field-help'

const providerNames = { elevenlabs: 'ElevenLabs', piper: 'Piper', openai: 'OpenAI' }
const groups = ['waiting', 'listening', 'research', 'research_loop', 'research_found', 'farewell_answered', 'farewell_incomplete', 'error'] as const
type Provider = keyof typeof providerNames
type Cue = { id: string; group: typeof groups[number]; text: string; script: string; generated: boolean; can_generate: boolean }
type Profile = { id: string; name: string; built_in: boolean }
type Library = { provider: Provider; primary: Provider; providers: Provider[]; profile: string; profiles: Profile[]; cues: Cue[] }

export function AudioCues({ t }: { t: Labels }) {
  const { data, error, refresh } = useQuery<Library>('audio-cues')
  return data ? <CueList initial={data} t={t} /> : <QueryState error={error} refresh={refresh} t={t} />
}

function CueList({ initial, t }: { initial: Library; t: Labels }) {
  const [library, setLibrary] = useState(initial)
  const [pending, setPending] = useState('')
  const [loading, setLoading] = useState(false)
  const [playing, setPlaying] = useState('')
  const [error, setError] = useState('')
  const [edit, setEdit] = useState<CueEdit | null>(null)
  const audio = useRef<AudioContext | null>(null)
  const source = useRef<AudioBufferSourceNode | null>(null)
  const busy = loading || !!pending
  const activeProfile = library.profiles.find(profile => profile.id === library.profile)

  useEffect(() => () => {
    source.current?.stop()
    source.current = null
    void audio.current?.close()
    audio.current = null
  }, [])

  function stop() {
    source.current?.stop()
    source.current = null
    setPlaying('')
  }

  async function selectProvider(provider: string) {
    stop()
    setError('')
    setLoading(true)
    try {
      setLibrary(await read<Library>('audio-cues?' + new URLSearchParams({ provider })))
    } catch (cause) {
      setError(message(cause, t))
    } finally {
      setLoading(false)
    }
  }

  async function play(cue: Cue) {
    stop()
    setError('')
    setPending(cue.id)
    try {
      const context = audio.current ?? (audio.current = new AudioContext())
      await context.resume()
      const { audio: encoded } = await post<{ audio: string }>('audio-cues/play', { provider: library.provider, profile: library.profile, id: cue.id })
      if (context.state === 'closed') return
      setLibrary(current => ({ ...current, cues: current.cues.map(item => item.id === cue.id ? { ...item, generated: true } : item) }))
      const buffer = await context.decodeAudioData(Uint8Array.from(atob(encoded), char => char.charCodeAt(0)).buffer)
      if (audio.current !== context) return
      const clip = context.createBufferSource()
      source.current = clip
      clip.buffer = buffer
      clip.connect(context.destination)
      clip.onended = () => {
        if (source.current === clip) {
          source.current = null
          setPlaying('')
        }
      }
      clip.start()
      setPlaying(cue.id)
    } catch (cause) {
      setError(cause instanceof DOMException ? t.audioCuePlaybackFailed : message(cause, t))
    } finally {
      setPending('')
    }
  }

  function openEditor(value: CueEdit) {
    setError('')
    setEdit(value)
  }

  function closeEditor() {
    setError('')
    setEdit(null)
  }

  async function change(fields: Record<string, string>) {
    stop()
    setError('')
    setLoading(true)
    try {
      setLibrary(await post<Library>('audio-cues', { provider: library.provider, profile: library.profile, ...fields }))
      closeEditor()
    } catch (cause) {
      setError(message(cause, t))
    } finally {
      setLoading(false)
    }
  }

  return <div className="stack">
    <div className="grid items-end gap-4 lg:grid-cols-2">
      <div className="min-w-0 space-y-2">
        <p id="cue-profile-label" className="text-sm font-medium">{t.audioCueProfile}</p>
        <div className="flex flex-wrap items-center gap-2" role="group" aria-labelledby="cue-profile-label">
          {library.profiles.map(profile => {
            const selected = profile.id === library.profile
            const actionLabel = profile.built_in ? t.audioCueCopyProfile : t.audioCueDeleteProfile
            return <div key={profile.id} className={'inline-flex max-w-full items-center rounded-full border' + (selected ? ' border-primary bg-accent' : '')}>
              <Button type="button" size="sm" variant="ghost" className="min-w-0 shrink rounded-l-full rounded-r-none"
                title={profile.name} aria-pressed={selected} disabled={busy}
                onClick={() => { if (!selected) void change({ action: 'select_profile', profile: profile.id }) }}>
                <span className="truncate">{profile.name}</span>
              </Button>
              <Button type="button" size="icon" variant="ghost" className="size-8 rounded-l-none rounded-r-full border-l"
                disabled={busy} title={actionLabel} aria-label={actionLabel + ' · ' + profile.name}
                onClick={() => openEditor(profile.built_in ? { action: 'copy_profile', id: profile.id }
                  : { action: 'delete_profile', id: profile.id, name: profile.name })}>
                {profile.built_in ? <Copy aria-hidden="true" /> : <Trash2 aria-hidden="true" />}
              </Button>
            </div>
          })}
          <Button type="button" variant="outline" size="icon" disabled={busy} aria-label={t.audioCueNewProfile}
            onClick={() => openEditor({ action: 'create_profile' })}><Plus aria-hidden="true" /></Button>
        </div>
      </div>
      <div className="min-w-0 space-y-2">
        <label htmlFor="cue-tts" className="text-sm font-medium">{t.audioCueTts}</label>
        <SelectField id="cue-tts" label={t.audioCueTts} value={library.provider} disabled={busy}
          options={library.providers.map(provider => ({ value: provider, label: providerNames[provider],
            tag: provider === library.primary ? { label: t.audioCueActiveTts, tone: 'local' } : undefined }))}
          onChange={provider => void selectProvider(provider)} />
      </div>
    </div>
    {edit && <CueEditor edit={edit} busy={busy} error={error} t={t} close={closeEditor} save={fields => void change(fields)} />}
    {error && !edit && <p className="notice" role="alert">{error}</p>}
    {activeProfile && groups.map(group => {
      const cues = library.cues.filter(cue => cue.group === group)
      return <section key={group} className="space-y-3" aria-labelledby={'cue-group-' + group}>
        <h2 id={'cue-group-' + group} className="flex items-baseline gap-2 text-base font-semibold">
          {t.audioCueGroups[group]} <span className="text-sm font-normal text-muted-foreground">({cues.length})</span>
          <FieldHelp label={t.labels.info + ' · ' + t.audioCueGroups[group]}
            notes={[t.audioCueRandomHelp, t.audioCueActivation + ': ' + t.audioCueTriggers[group]]} />
        </h2>
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {cues.map(cue => <Card key={cue.id} className="gap-0 p-0">
            <CardContent className="grid h-full min-w-0 grid-cols-[minmax(0,1fr)_auto] grid-rows-[1fr_auto] items-start gap-x-3 gap-y-2 p-4">
              <p className="wrap-anywhere text-sm font-medium">{cue.text}</p>
              <div className="flex gap-1">
                <Button type="button" size="icon" variant="outline" disabled={busy || (!cue.generated && !cue.can_generate)}
                  aria-label={(playing === cue.id ? t.audioCueStop : t.audioCuePlay) + ' · ' + cue.text}
                  onClick={() => playing === cue.id ? stop() : void play(cue)}>
                  {playing === cue.id ? <Square aria-hidden="true" /> : <Play aria-hidden="true" />}
                </Button>
                {!activeProfile.built_in && <>
                  <Button type="button" size="icon" variant="ghost" disabled={busy} aria-label={t.audioCueEdit + ' · ' + cue.text}
                    onClick={() => openEditor({ action: 'save_cue', group, id: cue.id, script: cue.script })}><Pencil aria-hidden="true" /></Button>
                  <Button type="button" size="icon" variant="ghost" disabled={busy} aria-label={t.audioCueDelete + ' · ' + cue.text}
                    onClick={() => openEditor({ action: 'delete_cue', id: cue.id, name: cue.text })}><Trash2 aria-hidden="true" /></Button>
                </>}
              </div>
              <div className="col-span-2 justify-self-start" role="status">
                {!cue.generated && cue.can_generate && pending !== cue.id
                  ? <FieldHelp label={t.audioCueNotGenerated} notes={[t.audioCueNotGeneratedHelp]}
                      triggerClassName="status-pill warning cue-status-help">{t.audioCueNotGenerated}</FieldHelp>
                  : <span className={'status-pill ' + (cue.generated ? 'success' : 'warning')}>
                      {pending === cue.id ? (cue.generated ? t.audioCueLoading : t.audioCueGenerating)
                        : playing === cue.id ? t.audioCuePlaying : cue.generated ? t.audioCueGenerated : t.audio_cue_missing}
                    </span>}
              </div>
            </CardContent>
          </Card>)}
          {!activeProfile.built_in && <Button type="button" size="icon" variant="outline" className={'size-14 place-self-center border-dashed' + (cues.length ? '' : ' col-span-full')} disabled={busy}
            aria-label={t.audioCueAdd + ' · ' + t.audioCueGroups[group]}
            onClick={() => openEditor({ action: 'save_cue', group, id: '', script: '' })}><Plus className="size-5" aria-hidden="true" /></Button>}
        </div>
      </section>
    })}
  </div>
}
