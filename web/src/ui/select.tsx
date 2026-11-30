import * as Select from '@radix-ui/react-select'
import { Check, ChevronDown } from 'lucide-react'
import type { ReactNode } from 'react'

type Option = { value: string; label: string; detail?: string; icon?: ReactNode }

export function SelectField({ id, label, description, value, options, disabled, onChange }: {
  id?: string
  label: string
  description?: string
  value: string
  options: Option[]
  disabled?: boolean
  onChange: (value: string) => void
}) {
  const selected = options.find((option) => option.value === value)
  return (
    <Select.Root value={'option:' + value} disabled={disabled} onValueChange={(next) => onChange(next.slice(7))}>
      <Select.Trigger className="dashboard-select-trigger" id={id} aria-label={label} aria-describedby={description}>
        <Select.Value>
          <span className="dashboard-option-label">{selected?.icon}<span>{selected?.label ?? value}</span></span>
        </Select.Value>
        <Select.Icon asChild><ChevronDown size={16} aria-hidden="true" /></Select.Icon>
      </Select.Trigger>
      <Select.Portal>
        <Select.Content className="dashboard-picker-surface" position="popper" align="start" sideOffset={6} collisionPadding={12}>
          <Select.Viewport className="dashboard-select-options">
            {options.map((option) => (
              <Select.Item className="dashboard-picker-option" value={'option:' + option.value} key={option.value}>
                <Select.ItemText>
                  <span className="dashboard-option-label">{option.icon}<span>{option.label}</span></span>
                </Select.ItemText>
                {option.detail && <span className="picker-option-detail">{option.detail}</span>}
                <span className="picker-option-check"><Select.ItemIndicator><Check size={15} aria-hidden="true" /></Select.ItemIndicator></span>
              </Select.Item>
            ))}
          </Select.Viewport>
        </Select.Content>
      </Select.Portal>
    </Select.Root>
  )
}
