import { useEffect, useRef, useState } from 'react'
import { message, type Labels } from './api'
import { Button } from './ui/button'

type Model = { id: string; name: string }
type Provider = 'groq' | 'openrouter'

async function readCatalog<T>(filters: Record<string, string>, signal: AbortSignal): Promise<T> {
  const response = await fetch('/api/intent-models?' + new URLSearchParams(filters), {
    cache: 'no-store', signal,
  })
  if (!response.ok) throw new Error('model_catalog_unavailable')
  return response.json()
}

export function IntentModelCatalog({ provider, disabled, onSelect, t }: {
  provider: Provider; disabled: boolean; onSelect: (model: string) => void; t: Labels
}) {
  const [models, setModels] = useState<Model[]>([])
  const [status, setStatus] = useState('')
  const [pending, setPending] = useState(false)
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])

  async function run(action: (signal: AbortSignal) => Promise<void>) {
    const controller = new AbortController()
    request.current?.abort()
    request.current = controller
    setPending(true)
    setStatus(t.modelCatalogLoading)
    try {
      await action(controller.signal)
    } catch (error) {
      if (!controller.signal.aborted) setStatus(message(error, t))
    } finally {
      if (request.current === controller && !controller.signal.aborted) setPending(false)
    }
  }

  function loadModels() {
    return run(async (signal) => {
      const result = await readCatalog<{ models: Model[] }>({ provider }, signal)
      if (signal.aborted) return
      setModels(result.models)
      setStatus(result.models.length ? '' : t.modelCatalogEmpty)
    })
  }

  function chooseModel(model: string) {
    if (!model) return
    if (provider === 'groq') {
      onSelect(model)
      setStatus('')
      return
    }
    return run(async (signal) => {
      const result = await readCatalog<{ compatible: boolean }>({ provider, model }, signal)
      if (signal.aborted) return
      if (!result.compatible) {
        setStatus(t.modelCatalogIncompatible)
        return
      }
      onSelect(model)
      setStatus('')
    })
  }

  return (
    <div className="setting-field">
      <Button type="button" variant="outline" className="w-fit" onClick={loadModels} disabled={disabled || pending}>
        {t.modelCatalogLoad}
      </Button>
      {models.length > 0 && (
        <select aria-label={t.modelCatalogSelect} value="" disabled={disabled || pending} onChange={(event) => chooseModel(event.target.value)}>
          <option value="">{t.modelCatalogSelect}</option>
          {models.map(({ id, name }) => <option value={id} key={id}>{name === id ? id : `${name} (${id})`}</option>)}
        </select>
      )}
      {status && <small role="status">{status}</small>}
    </div>
  )
}
