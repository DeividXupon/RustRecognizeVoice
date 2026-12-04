import { useState, type FormEvent } from 'react'
import { ChevronRight } from 'lucide-react'
import { message, post, type Labels } from './api'
import { QueryState, useQuery } from './observe'
import { Button } from './ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from './ui/card'
import { FieldHelp } from './ui/field-help'
import { Input } from './ui/input'
import { SelectField } from './ui/select'

type Profile = { id: string; name: string; text: string; voice: string }
type DefaultProfile = Omit<Profile, 'name'> & { language: 'en' | 'pt-BR' }
type Library = { active_id: string; default_id: string; profiles: Profile[]; defaults: DefaultProfile[] }
type Change = Library & { id: string; revision: number | null }
const blank: Profile = { id: '', name: '', text: '', voice: '' }

export function Personalities({ t }: { t: Labels }) {
  const { data, error, refresh } = useQuery<Library>('personalities')
  return data ? <ProfileForm initial={data} t={t} /> : <QueryState error={error} refresh={refresh} t={t} />
}

function ProfileForm({ initial, t }: { initial: Library; t: Labels }) {
  const [library, setLibrary] = useState(initial)
  const [editor, setEditor] = useState<Profile | DefaultProfile>(() =>
    findProfile(initial, initial.active_id || initial.default_id))
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const label = (profile: Profile | DefaultProfile) => 'language' in profile
    ? profile.language === 'en' ? t.defaultPersonalityEnglish : t.defaultPersonalityPortuguese
    : profile.name
  const options = [...library.defaults, ...library.profiles].map(p => ({ value: p.id, label: label(p) }))
  const draft = 'language' in editor ? null : editor
  const original = library.profiles.find(p => p.id === draft?.id) ?? blank
  const dirty = draft !== null && (draft.name !== original.name || draft.text !== original.text || draft.voice !== original.voice)

  async function change(fields: Record<string, string>) {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const updated = await post<Change>('personalities', fields)
      setLibrary(updated)
      if (fields.action === 'save') {
        setEditor(findProfile(updated, updated.id))
      } else if (!dirty) {
        setEditor(findProfile(updated, updated.active_id || updated.default_id))
      }
      setNotice(updated.revision === null ? t.personalitySaved : t.personalityScheduled)
    } catch (cause) {
      setError(message(cause, t))
    } finally {
      setBusy(false)
    }
  }

  function save(event: FormEvent) {
    event.preventDefault()
    if (draft) void change({ action: 'save', ...draft })
  }

  return (
    <div className="stack personality-layout">
      <Card>
        <CardHeader>
          <CardTitle>{t.activePersonality}</CardTitle>
          <CardDescription>{t.activePersonalityHint}</CardDescription>
        </CardHeader>
        <CardContent>
          <SelectField label={t.activePersonality} value={library.active_id || library.default_id} disabled={busy}
            options={options}
            onChange={id => void change({ action: 'activate', id })} />
        </CardContent>
      </Card>
      <Card className="personality-editor">
        <CardHeader><CardTitle>{t.personalityProfiles}</CardTitle></CardHeader>
        <CardContent className="flex flex-1 flex-col">
          <form className="fields" onSubmit={save}>
            <div className="personality-profile-fields">
              <div className="setting-field">
                <label htmlFor="edit-personality">{t.editPersonality}</label>
                <SelectField id="edit-personality" label={t.editPersonality} value={editor.id} disabled={busy || dirty}
                  options={[...options, { value: '', label: t.newPersonality }]}
                  onChange={id => {
                    setEditor(findProfile(library, id))
                    setError('')
                    setNotice('')
                  }} />
              </div>
              <label>{t.personalityName}
                <Input required maxLength={80} value={label(editor)} disabled={busy} readOnly={!draft}
                  onChange={e => { if (draft) setEditor({ ...draft, name: e.target.value }) }} />
              </label>
            </div>
            {!draft && <p className="text-sm text-muted-foreground">{t.defaultPersonalityHint}</p>}
            <div className="setting-field personality-prompt">
              <label htmlFor="personality-text">{t.personalityText}</label>
              <textarea id="personality-text" className="dashboard-control" rows={7} maxLength={8000} value={editor.text} disabled={busy}
                readOnly={!draft} onChange={e => { if (draft) setEditor({ ...draft, text: e.target.value }) }} />
            </div>
            <VoiceDirections key={editor.id} value={editor.voice} disabled={busy} readOnly={!draft} t={t}
              onChange={voice => { if (draft) setEditor({ ...draft, voice }) }} />
            {draft && <div className="actions">
              <Button disabled={busy || !dirty || !draft.name.trim()}>{t.savePersonality}</Button>
              {dirty && <Button type="button" variant="outline" disabled={busy}
                onClick={() => { setEditor(original); setError(''); setNotice('') }}>{t.discardChanges}</Button>}
            </div>}
          </form>
        </CardContent>
      </Card>
      {notice && <p role="status">{notice}</p>}
      {error && <p role="alert">{error}</p>}
    </div>
  )
}

function findProfile(library: Library, id: string) {
  return library.profiles.find(p => p.id === id) ?? library.defaults.find(p => p.id === id) ?? blank
}

function VoiceDirections({ value, disabled, readOnly, onChange, t }: {
  value: string; disabled: boolean; onChange: (value: string) => void; t: Labels
  readOnly: boolean
}) {
  const [open, setOpen] = useState(readOnly)
  return (
    <div className="setting-field">
      <div className="flex items-center gap-1">
        <button type="button" id="voice-directions-label" className="inline-flex items-center gap-1 text-left"
          aria-expanded={open} aria-controls="voice-directions" onClick={() => setOpen(!open)}>
          <ChevronRight size={16} aria-hidden="true" className={open ? 'rotate-90' : undefined} />
          {readOnly ? t.defaultVoiceDirections : t.voiceDirections}
        </button>
        {!readOnly && <FieldHelp label={t.labels.info + ' · ' + t.voiceDirections} notes={[t.voiceDirectionsHint]} />}
      </div>
      <textarea id="voice-directions" hidden={!open} className="dashboard-control" aria-labelledby="voice-directions-label"
        rows={4} maxLength={8000} value={value} disabled={disabled} readOnly={readOnly} onChange={e => onChange(e.target.value)} />
    </div>
  )
}
