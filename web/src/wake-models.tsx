import { useState, type FormEvent } from 'react'
import { message, post, type Labels } from './api'
import { QueryState, useQuery } from './observe'
import { Button } from './ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from './ui/card'
import { Input } from './ui/input'
import { FieldHelp } from './ui/field-help'

type Metrics = { bytes: number | null; parameters: number | null; macs: number | null }
type Library = { active_id: string; models: { id: string; name: string; threshold: number; metrics: Metrics }[] }
const MAX_FILE_BYTES = 8 * 1024 * 1024

function ModelMetrics({ metrics, t }: { metrics: Metrics; t: Labels }) {
  const locale = document.documentElement.lang
  const { bytes, parameters, macs } = metrics
  const complexity = macs === null ? t.wakeComplexityUnknown
    : macs < 250_000 ? t.wakeComplexityLight : macs < 1_000_000 ? t.wakeComplexityMedium : t.wakeComplexityHeavy
  return <span className="block text-sm text-muted-foreground">
    <span className="block">{t.wakeComplexity}{' '}{complexity}
      {macs !== null && <> · {macs.toLocaleString(locale)} {t.wakeMacs}</>}
    </span>
    {(parameters !== null || bytes !== null) && <span className="block">
      {parameters !== null && <>{parameters.toLocaleString(locale)} {t.wakeParameters}</>}
      {parameters !== null && bytes !== null && ' · '}
      {bytes !== null && <>{(bytes / (1024 * 1024)).toLocaleString(locale, { maximumFractionDigits: 2 })} MiB</>}
    </span>}
  </span>
}

export function WakeModels({ t }: { t: Labels }) {
  const { data, error, refresh } = useQuery<Library & { locked: boolean }>('wake-models')
  return data ? <WakeModelForm initial={data} locked={data.locked} t={t} />
    : <QueryState error={error} refresh={refresh} t={t} />
}

function WakeModelForm({ initial, locked, t }: { initial: Library; locked: boolean; t: Labels }) {
  const [library, setLibrary] = useState(initial)
  const [name, setName] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')

  async function change(request: () => Promise<Library>, success = '') {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      setLibrary(await request())
      setNotice(success)
    } catch (cause) {
      setError(message(cause, t))
    } finally {
      setBusy(false)
    }
  }

  function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!file) return
    const form = event.currentTarget
    void change(async () => {
      if (!file.name.toLowerCase().endsWith('.onnx') || file.size === 0) throw new Error('wake_invalid_model')
      if (file.size > MAX_FILE_BYTES) throw new Error('wake_model_too_large')
      const query = new URLSearchParams({ name: name.trim(), filename: file.name })
      const response = await fetch('/api/wake-models/upload?' + query, {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: file,
      })
      const result = await response.json().catch(() => ({}))
      if (!response.ok) throw new Error(result.error || 'wake_invalid_model')
      form.reset()
      setName('')
      setFile(null)
      return result
    }, t.wakeModelUploaded)
  }

  return (
    <div className="grid items-start gap-4 lg:grid-cols-2">
      <fieldset className="min-w-0 space-y-3" aria-busy={busy} aria-describedby="wake-selection-hint">
        <legend className="font-semibold">{t.wakeModels}</legend>
        <CardDescription id="wake-selection-hint">{locked ? t.wake_model_locked : t.activeWakeModelHint}</CardDescription>
        <div className="grid gap-3">
          {library.models.map(model => {
            const selected = model.id === library.active_id
            const nameId = `wake-name-${model.id}`
            const thresholdId = `wake-threshold-${model.id}`
            return (
              <Card key={model.id} className={'min-w-0 gap-0 p-0' + (selected ? ' border-primary' : '')}>
                <label className={'flex h-full items-start gap-3 rounded-xl p-4 focus-within:ring-2 focus-within:ring-ring' + (busy || locked ? '' : ' cursor-pointer hover:bg-muted')}>
                  <input type="radio" name="wake-model" value={model.id} checked={selected}
                    className="mt-0.5 size-4 shrink-0 accent-primary" aria-labelledby={nameId} aria-describedby={thresholdId}
                    disabled={locked} aria-disabled={busy} onChange={() => {
                      if (!busy) void change(() => post<Library>('wake-models', { id: model.id }))
                    }} />
                  <span className="min-w-0 space-y-1">
                    <span id={nameId} className="block wrap-anywhere font-semibold">{model.name}</span>
                    <ModelMetrics metrics={model.metrics} t={t} />
                  </span>
                </label>
                <form key={model.threshold} className="space-y-2 border-t px-4 py-3" onSubmit={event => {
                  event.preventDefault()
                  if (busy || locked) return
                  const raw = new FormData(event.currentTarget).get('threshold')
                  if (typeof raw === 'string') {
                    void change(() => post<Library>('wake-models', { id: model.id, threshold: raw.replace(',', '.') }), t.wakeThresholdSaved)
                  }
                }}>
                  <div className="flex items-center gap-1 text-sm font-medium">
                    <label htmlFor={thresholdId}>{t.wakeThreshold}</label>
                    <FieldHelp label={t.wakeThresholdHelpLabel} notes={[t.wakeThresholdHelp]} />
                  </div>
                  <div className="flex items-center gap-2">
                    <Input id={thresholdId} name="threshold" inputMode="decimal" className="min-w-0 max-w-32 flex-1"
                      aria-label={t.wakeThreshold + ' · ' + model.name} defaultValue={String(model.threshold)} required disabled={busy || locked} />
                    <Button size="sm" variant="outline" className="h-9 shrink-0" disabled={busy || locked}>{t.saveWakeThreshold}</Button>
                  </div>
                </form>
              </Card>
            )
          })}
        </div>
      </fieldset>
      <Card className="min-w-0">
        <CardHeader>
          <CardTitle role="heading" aria-level={2}>{t.addWakeModel}</CardTitle>
          <CardDescription>{t.addWakeModelHint}</CardDescription>
        </CardHeader>
        <CardContent>
          <form className="fields" onSubmit={upload}>
            <label>{t.wakeModelName}
              <Input required maxLength={80} value={name} disabled={busy} onChange={e => setName(e.target.value)} />
            </label>
            <label>{t.wakeModelFile}
              <Input required type="file" accept=".onnx" disabled={busy} onChange={e => setFile(e.target.files?.[0] ?? null)} />
            </label>
            <div className="actions">
              <Button disabled={busy || !file || !name.trim()}>{busy ? t.saving : t.uploadWakeModel}</Button>
            </div>
          </form>
        </CardContent>
      </Card>
      {notice && <p className="notice lg:col-span-2" role="status">{notice}</p>}
      {error && <p className="notice lg:col-span-2" role="alert">{error}</p>}
    </div>
  )
}
