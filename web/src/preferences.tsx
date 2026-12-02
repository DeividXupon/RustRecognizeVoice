import { useMemo, type ComponentProps, type FormEventHandler, type ReactNode } from 'react'
import { Globe2, Languages, MessagesSquare, RotateCcw, type LucideIcon } from 'lucide-react'
import type { Field, Labels } from './api'

export type FieldPresentation = {
  label?: string
  hint?: string
  unit?: string
  input?: Pick<ComponentProps<'input'>, 'type' | 'inputMode' | 'min' | 'max' | 'step' | 'required' | 'list' | 'placeholder' | 'maxLength' | 'pattern'>
}

function Section({ id, icon: Icon, title, description, children }: {
  id: string; icon: LucideIcon; title: string; description: string; children: ReactNode
}) {
  return <section className="preferences-section" aria-labelledby={id}>
    <header className="preferences-heading">
      <span className="preferences-icon"><Icon size={19} aria-hidden="true" /></span>
      <div><h2 id={id}>{title}</h2><p>{description}</p></div>
    </header>
    <div className="preferences-fields">{children}</div>
  </section>
}

export function Preferences({ t, field, controls, save }: {
  t: Labels
  field: (key: Field, display?: FieldPresentation) => ReactNode
  controls: ReactNode
  save: FormEventHandler<HTMLFormElement>
}) {
  const timeZoneOptions = useMemo(() => Intl.supportedValuesOf?.('timeZone')
    .filter(zone => zone !== 'UTC').map(zone => <option key={zone} value={zone} />), [])
  const minutes = { type: 'number', inputMode: 'numeric', min: 1, max: 1440, step: 1, required: true } as const
  return <form onSubmit={save} className="preferences-form">
    <div className="preferences-sections">
      <Section id="preferences-language" icon={Languages} title={t.preferencesLanguage} description={t.preferencesLanguageHint}>
        {field('ui_language')}
        {field('speech_language', { hint: t.speechLanguageHint, input: { required: true, list: 'speech-tags', pattern: '[a-z]{2,3}(-[A-Z][a-z]{3})?(-([A-Z]{2}|[0-9]{3}))?' } })}
        <datalist id="speech-tags">
          {Object.entries(t.speechLanguages).map(([tag, name]) => <option key={tag} value={tag}>{name}</option>)}
        </datalist>
      </Section>
      <Section id="preferences-region" icon={Globe2} title={t.preferencesRegion} description={t.preferencesRegionHint}>
        {field('timezone', { hint: t.timeHint, input: { required: true, list: 'time-zones' } })}
        <datalist id="time-zones">
          <option value="auto">{t.hostTimeZone}</option>
          <option value="UTC">UTC</option>
          {timeZoneOptions}
        </datalist>
        {field('holiday_region', { hint: t.holidayRegionHint, input: { pattern: '[A-Za-z]{2}', maxLength: 2, placeholder: t.holidayRegionExample } })}
        {field('weather_location', { input: { maxLength: 160, placeholder: t.weatherCityExample } })}
        {field('units')}
      </Section>
      <Section id="preferences-memory" icon={MessagesSquare} title={t.preferencesMemory} description={t.preferencesMemoryHint}>
        {field('conversation_initial_minutes', { label: t.memoryInitialLabel, unit: t.minutesUnit, input: minutes })}
        {field('conversation_extension_minutes', { label: t.memoryExtensionLabel, unit: t.minutesUnit, input: minutes })}
      </Section>
      <Section id="preferences-request" icon={RotateCcw} title={t.preferencesRequests} description={t.preferencesRequestsHint}>
        {field('max_replans', { input: { type: 'number', inputMode: 'numeric', min: 0, max: 3, step: 1, required: true } })}
      </Section>
    </div>
    {controls}
  </form>
}
