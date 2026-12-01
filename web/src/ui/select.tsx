import * as Select from '@radix-ui/react-select'
import { Check, ChevronDown } from 'lucide-react'
import { useContext, type ReactNode } from 'react'
import { PickerContainer } from './picker-container'

export type ServiceLocation = 'local' | 'cloud' | 'remote'
type Tag = { label: string; tone: ServiceLocation }
type Option = { value: string; label: string; detail?: string; icon?: ReactNode; tag?: Tag; disabled?: boolean }

function OptionTag({ tag }: { tag: Tag }) {
  return <span className="picker-option-tag" data-tone={tag.tone}>{tag.label}</span>
}

export function SelectField({ id, label, description, value, options, placeholder, disabled, onChange }: {
  id?: string
  label: string
  description?: string
  value: string
  placeholder?: string
  options: Option[]
  disabled?: boolean
  onChange: (value: string) => void
}) {
  const container = useContext(PickerContainer)
  const selected = options.find((option) => option.value === value)
  return (
    <Select.Root value={'option:' + value} disabled={disabled} onValueChange={(next) => onChange(next.slice(7))}>
      <Select.Trigger className="dashboard-control dashboard-select-trigger" id={id} aria-label={label} aria-describedby={description} aria-description={selected?.tag?.label}>
        <Select.Value>
          <span className="dashboard-option-label">{selected?.icon}<span>{selected?.label ?? placeholder ?? value}</span></span>
        </Select.Value>
        {selected?.tag && <OptionTag tag={selected.tag} />}
        <Select.Icon asChild><ChevronDown size={16} aria-hidden="true" /></Select.Icon>
      </Select.Trigger>
      <Select.Portal container={container}>
        <Select.Content className="dashboard-picker-surface" position="popper" align="start" sideOffset={6} collisionPadding={12}>
          <Select.Viewport className="dashboard-select-options">
            {options.map((option) => (
              <Select.Item className="dashboard-picker-option" value={'option:' + option.value} key={option.value}
                disabled={option.disabled} aria-description={option.tag?.label}>
                <Select.ItemText>
                  <span className="dashboard-option-label">{option.icon}<span>{option.label}</span></span>
                </Select.ItemText>
                {(option.detail || option.tag) && <span className="picker-option-meta">
                  {option.detail && <span className="picker-option-detail">{option.detail}</span>}
                  {option.tag && <OptionTag tag={option.tag} />}
                </span>}
                <span className="picker-option-check"><Select.ItemIndicator><Check size={15} aria-hidden="true" /></Select.ItemIndicator></span>
              </Select.Item>
            ))}
          </Select.Viewport>
        </Select.Content>
      </Select.Portal>
    </Select.Root>
  )
}
