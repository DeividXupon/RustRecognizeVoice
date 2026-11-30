import { useContext, useEffect, useId, useRef, useState, type KeyboardEvent } from 'react'
import * as Popover from '@radix-ui/react-popover'
import { Check, ChevronDown, Search } from 'lucide-react'
import { message, type Labels } from './api'
import { modelBrand, ProviderIcon } from './provider-icon'
import { PickerContainer } from './ui/picker-container'
import { Button } from './ui/button'
import { Input } from './ui/input'

type Model = {
  id: string
  name: string
  context_tokens?: number
  parameters?: number
  free?: boolean
}
type Capability = 'intent' | 'writer'

async function readCatalog<T>(filters: Record<string, string>, signal: AbortSignal): Promise<T> {
  const response = await fetch('/api/models?' + new URLSearchParams(filters), { cache: 'no-store', signal })
  if (!response.ok) throw new Error('model_catalog_unavailable')
  return response.json()
}

function ModelFacts({ model, number, t }: { model: Model; number: Intl.NumberFormat; t: Labels }) {
  const inDialog = useContext(PickerContainer)
  const context = inDialog ? undefined : model.context_tokens
  return <span className="model-facts">
    {context && <span title={t.modelCatalogContext.replace('{count}', context.toLocaleString(number.resolvedOptions().locale))}>
      {t.modelCatalogContext.replace('{count}', context >= 1_000_000 && context < 1_050_000 ? '+1M' : number.format(context))}
    </span>}
    {model.parameters && <span>{t.modelCatalogParameters.replace('{count}', number.format(model.parameters))}</span>}
    {model.free && <span className="model-free">{t.modelCatalogFree}</span>}
  </span>
}

export function ModelPicker({ id, provider, capability, credentialsConfigured, language, value, excluded, disabled, onChange, onAvailability, t }: {
  id: string; provider: string; capability: Capability; credentialsConfigured: boolean; language: string
  value: string; excluded?: string; disabled: boolean; onChange: (model: string) => void; t: Labels
  onAvailability?: (id: string, free: boolean) => void
}) {
  const container = useContext(PickerContainer)
  const [catalog, setCatalog] = useState<{ models: Model[]; state: 'loading' | 'ready' | 'error' }>({ models: [], state: 'loading' })
  const [retry, setRetry] = useState(0)
  const [open, setOpen] = useState(false)
  const [search, setSearch] = useState('')
  const [active, setActive] = useState(-1)
  const [checking, setChecking] = useState(false)
  const [notice, setNotice] = useState('')
  const choice = useRef<AbortController | null>(null)
  const list = useId()
  useEffect(() => {
    const controller = new AbortController()
    setCatalog({ models: [], state: 'loading' })
    readCatalog<{ models: Model[] }>({ provider, capability }, controller.signal).then(
      ({ models }) => { if (!controller.signal.aborted) setCatalog({ models, state: 'ready' }) },
      () => { if (!controller.signal.aborted) setCatalog({ models: [], state: 'error' }) },
    )
    return () => controller.abort()
  }, [provider, capability, credentialsConfigured, retry])
  useEffect(() => () => choice.current?.abort(), [])

  const terms = search.toLocaleLowerCase().trim().split(/\s+/)
  const available = catalog.models.filter((model) => model.id !== excluded)
  const matches = available.filter((model) => {
    const text = (model.name + ' ' + model.id).toLocaleLowerCase()
    return terms.every((term) => text.includes(term))
  })
  const current = catalog.models.find((model) => model.id === value)
  const brand = modelBrand(value)
  useEffect(() => {
    if (current) onAvailability?.(current.id, current.free === true)
  }, [current, onAvailability])
  const number = new Intl.NumberFormat(language || 'en', { notation: 'compact', maximumFractionDigits: 1 })

  function toggle(next: boolean) {
    choice.current?.abort()
    setChecking(false)
    setNotice('')
    setActive(-1)
    setSearch('')
    setOpen(next)
  }

  async function choose(model: Model) {
    if (disabled || checking) return
    if (provider === 'openrouter') {
      const controller = new AbortController()
      choice.current?.abort()
      choice.current = controller
      setChecking(true)
      setNotice('')
      try {
        const { compatible } = await readCatalog<{ compatible: boolean }>({ provider, capability, model: model.id }, controller.signal)
        if (controller.signal.aborted) return
        if (!compatible) {
          setNotice(t.modelCatalogIncompatible)
          return
        }
      } catch (error) {
        if (!controller.signal.aborted) setNotice(message(error, t))
        return
      } finally {
        if (!controller.signal.aborted) setChecking(false)
      }
    }
    onChange(model.id)
    toggle(false)
  }

  function navigate(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === 'Enter') {
      event.preventDefault()
      const model = matches[active] ?? matches[0]
      if (model) void choose(model)
    } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      if (!matches.length) return
      const next = event.key === 'ArrowDown' ? (active + 1) % matches.length
        : active <= 0 ? matches.length - 1 : active - 1
      setActive(next)
      document.getElementById(`${list}-${next}`)?.scrollIntoView({ block: 'nearest' })
    }
  }

  return (
    <Popover.Root open={open && !disabled} onOpenChange={toggle}>
      <Popover.Anchor asChild>
        <div className="model-picker-input">
          <div className={'model-picker-value' + (brand ? ' has-provider-icon' : '')}>
            <ProviderIcon brand={brand} />
            <Input id={id} value={value} onChange={(event) => onChange(event.target.value)} disabled={disabled} required maxLength={128} spellCheck={false} />
          </div>
          <Popover.Trigger asChild>
            <Button type="button" variant="outline" size="icon" aria-label={t.modelCatalogSelect} title={t.modelCatalogSelect} disabled={disabled}>
              <ChevronDown size={18} aria-hidden="true" />
            </Button>
          </Popover.Trigger>
        </div>
      </Popover.Anchor>
      {current && <ModelFacts model={current} number={number} t={t} />}
      <Popover.Portal container={container}>
        <Popover.Content className="dashboard-picker-surface model-picker-menu" align="start" sideOffset={6} collisionPadding={12} aria-label={t.modelCatalogSelect}>
          <div className="model-picker-search">
            <Search size={16} aria-hidden="true" />
            <Input role="combobox" aria-expanded="true" aria-autocomplete="list" aria-controls={list}
              aria-activedescendant={matches[active] ? `${list}-${active}` : undefined} aria-label={t.modelCatalogSearch} placeholder={t.modelCatalogSearch}
              value={search} onChange={(event) => { setSearch(event.target.value); setActive(-1) }} onKeyDown={navigate} />
          </div>
          <div className="model-picker-options" id={list} role="listbox" aria-label={t.modelCatalogSelect} aria-busy={catalog.state === 'loading' || checking}>
            {matches.map((model, index) => (
              <button type="button" role="option" tabIndex={-1} id={`${list}-${index}`} key={model.id} aria-selected={model.id === value}
                data-highlighted={index === active ? '' : undefined} disabled={checking} className="dashboard-picker-option model-option" onClick={() => void choose(model)}>
                <span className="model-option-label">
                  <ProviderIcon brand={modelBrand(model.id)} />
                  <span className="model-option-name"><strong>{model.name}</strong>{model.name !== model.id && <small>{model.id}</small>}</span>
                </span>
                <ModelFacts model={model} number={number} t={t} />
                <span className="picker-option-check">{model.id === value && <Check size={15} aria-hidden="true" />}</span>
              </button>
            ))}
          </div>
          {catalog.state === 'error' ? <div className="model-picker-message" role="status">
            {t.model_catalog_unavailable}<Button type="button" variant="outline" size="sm" onClick={() => setRetry((count) => count + 1)}>{t.modelCatalogRetry}</Button>
          </div> : (
            (notice || checking || !matches.length) && <p className="model-picker-message" role="status">{
              notice || (checking ? t.modelCatalogChecking : catalog.state === 'loading' ? t.modelCatalogLoading
                : available.length ? t.modelCatalogNoMatches : t.modelCatalogEmpty)
            }</p>
          )}
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  )
}
