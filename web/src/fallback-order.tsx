import { Fragment, useId, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { ArrowDown, ArrowRight, ArrowUp, AudioLines, Mic, Settings, Trash2, UserRound, X } from 'lucide-react'
import type { Labels } from './api'
import { ProviderIcon } from './provider-icon'
import { FieldHelp } from './ui/field-help'
import { Button } from './ui/button'
import { PickerContainer } from './ui/picker-container'
import { SelectField, type ServiceLocation } from './ui/select'

const adapterIcons = new Map([
  ['piper', AudioLines], ['uncloseai', Mic], ['sherpa_onnx', UserRound],
])

function AdapterIcon({ name, fallbackLabel }: { name: string; fallbackLabel?: string }) {
  const Icon = adapterIcons.get(name)
  return Icon ? <Icon size={16} aria-hidden="true" /> : <ProviderIcon brand={name} fallbackLabel={fallbackLabel} />
}

export function backupsAfterPrimaryChange(primary: string, backups: string[], next: string) {
  return backups.map(name => name === next ? primary : name).filter(name => name && name !== 'none')
}

export type FallbackProps = {
  t: Labels
  title: string
  providers: [string, string, string?][]
  selected: string[]
  primary: string
  busy: boolean
  onChange: (order: string[]) => void
  settings: (name: string) => ReactNode
  model?: (name: string) => string | undefined
  costLabel?: (name: string, model: string) => string | undefined
  location?: (name: string) => { label: string; tone: ServiceLocation } | undefined
}

export function FallbackOrder({ t, title, providers, selected, primary, busy, onChange, settings, model, costLabel, location }: FallbackProps) {
  const [dialog, setDialog] = useState<HTMLDialogElement | null>(null)
  const id = useId()
  const labels = new Map(providers.map(([name, label]) =>
    [name, name === 'uncloseai' ? 'UncloseAI' : name === 'sherpa_onnx' ? 'Sherpa-ONNX' : label]))
  const order = [primary, ...selected]
  const available = providers.filter(([name]) => name !== primary && name !== 'none' && !selected.includes(name))
  function move(index: number, offset: number) {
    const order = [...selected]
    order.splice(index + offset, 0, ...order.splice(index, 1))
    onChange(order)
  }

  function preview(name: string) {
    const modelId = model?.(name)
    const cost = costLabel?.(name, modelId ?? '')
    const tag = location?.(name)
    const tone = tag?.tone === 'cloud' ? 'remote' : tag?.tone
    return <span key={name} className="cascade-step">
      <span className="cascade-name"><AdapterIcon name={name} /><strong>{labels.get(name)}</strong>
      </span>
      <span className="cascade-tags">
        {modelId && <span className="cascade-model">{modelId}</span>}
        {cost && <span className="picker-option-tag cascade-free">{cost}</span>}
        {tone && <span className="picker-option-tag" data-tone={tone}>{t.serviceLocations[tone]}</span>}
      </span>
    </span>
  }

  return <>
    <button className="cascade-gear" type="button" disabled={busy} aria-haspopup="dialog" aria-controls={id}
      aria-label={t.fallbackOrder + ' · ' + title} aria-description={order.map(name => labels.get(name)).join(' → ')} title={t.fallbackOrder} onClick={() => dialog?.showModal()}>
      <Settings size={17} aria-hidden="true" />
      <span className="cascade-logos" aria-hidden="true">
        {order.map((name, index) => <Fragment key={name}>
          {index > 0 && <ArrowRight className="cascade-arrow" size={13} />}
          <span title={labels.get(name)}><AdapterIcon name={name} fallbackLabel={labels.get(name)} /></span>
        </Fragment>)}
      </span>
    </button>
    {createPortal(<dialog ref={setDialog} id={id} className="cascade-dialog" aria-labelledby={id + '-title'}
      onClick={event => { if (event.target === event.currentTarget) dialog?.close() }}>
      <PickerContainer.Provider value={dialog}>
        <div className="cascade-header">
          <Button type="button" variant="ghost" size="icon" className="cascade-close" aria-label={t.close} onClick={() => dialog?.close()}><X /></Button>
          <div><small>{title}</small><h2 id={id + '-title'}>
            <FieldHelp side="top" label={t.fallbackOrder} notes={[t.fallbackHint]}>{t.fallbackOrder}</FieldHelp>
          </h2></div>
        </div>
        <div className="cascade-editor fields">
          <ol className="cascade-timeline">{order.map((name, index) => <li key={name}>
            <span className="cascade-position">{t.fallbackPositions[index] ?? index + 1}</span>
            <div className="cascade-item">
              <div className="cascade-edit-row">
                {preview(name)}
                {index > 0 && <div className="fallback-actions">
                  {selected.length > 1 && <>
                    <Button type="button" variant="ghost" size="icon" title={t.moveUp + ' · ' + labels.get(name)} disabled={busy || index === 1} onClick={() => move(index - 1, -1)}><ArrowUp /></Button>
                    <Button type="button" variant="ghost" size="icon" title={t.moveDown + ' · ' + labels.get(name)} disabled={busy || index === selected.length} onClick={() => move(index - 1, 1)}><ArrowDown /></Button>
                  </>}
                  <Button type="button" variant="ghost" size="icon" title={t.removeFallback + ' · ' + labels.get(name)} disabled={busy} onClick={() => onChange(selected.filter(item => item !== name))}><Trash2 /></Button>
                </div>}
              </div>
              {index > 0 && settings(name)}
            </div>
          </li>)}</ol>
          {available.length > 0 && <SelectField label={t.addFallback + ' · ' + title} value="" placeholder={t.addFallback} disabled={busy}
            options={available.map(([value, label]) => ({ value, label, icon: <AdapterIcon name={value} />, tag: location?.(value) }))}
            onChange={name => onChange([...selected, name])} />}
        </div>
      </PickerContainer.Provider>
    </dialog>, document.body)}
  </>
}
