import { useEffect, useRef, type FormEvent } from 'react'
import type { Labels } from './api'
import { Button } from './ui/button'
import { Input } from './ui/input'

type Group = keyof Labels['audioCueGroups']
export type CueEdit =
  | { action: 'create_profile' }
  | { action: 'copy_profile'; id: string }
  | { action: 'delete_profile'; id: string; name: string }
  | { action: 'save_cue'; group: Group; id: string; script: string }
  | { action: 'delete_cue'; id: string; name: string }

export function CueEditor({ edit, busy, error, t, close, save }: {
  edit: CueEdit; busy: boolean; error: string; t: Labels
  close: () => void; save: (fields: Record<string, string>) => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const element = dialog.current
    element?.showModal()
    return () => element?.close()
  }, [])
  const title = edit.action === 'create_profile' ? t.audioCueNewProfile
    : edit.action === 'copy_profile' ? t.audioCueCopyProfile
    : edit.action === 'delete_profile' ? t.audioCueDeleteProfile
    : edit.action === 'delete_cue' ? t.audioCueDelete
    : edit.id ? t.audioCueEdit : t.audioCueAdd

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const data = new FormData(event.currentTarget)
    const fields: Record<string, string> = { action: edit.action }
    if (edit.action === 'create_profile' || edit.action === 'copy_profile') fields.name = String(data.get('name') ?? '')
    if (edit.action === 'save_cue') Object.assign(fields, { id: edit.id, group: edit.group, script: String(data.get('script') ?? '') })
    if (edit.action === 'delete_cue') fields.id = edit.id
    if (edit.action === 'delete_profile' || edit.action === 'copy_profile') fields.profile = edit.id
    save(fields)
  }

  return <dialog ref={dialog} className="audio-cue-dialog"
    aria-labelledby="cue-dialog-title" onCancel={event => { event.preventDefault(); if (!busy) close() }}>
    <form className="fields grid gap-4" onSubmit={submit}>
      <h2 className="text-lg font-semibold" id="cue-dialog-title">{title}</h2>
      {(edit.action === 'create_profile' || edit.action === 'copy_profile') && <label className="grid gap-2">{t.audioCueProfileName}
        <Input required autoFocus name="name" maxLength={80} disabled={busy} />
      </label>}
      {edit.action === 'save_cue' && <label className="grid gap-2">{t.audioCueText}
        <textarea required autoFocus name="script" maxLength={600} rows={4} defaultValue={edit.script}
          disabled={busy} className="dashboard-control h-auto resize-y py-2" />
      </label>}
      {'name' in edit && <p className="wrap-anywhere text-sm">{edit.name}</p>}
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      <div className="flex justify-end gap-2">
        <Button type="button" variant="outline" disabled={busy} onClick={close}>{t.cancel}</Button>
        {'name' in edit ? <Button variant="destructive" disabled={busy}>{t.audioCueConfirmDelete}</Button>
          : <Button disabled={busy}>{t.audioCueSave}</Button>}
      </div>
    </form>
  </dialog>
}
