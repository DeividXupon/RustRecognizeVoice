import { useContext, useState, type ReactNode } from 'react'
import * as Tooltip from '@radix-ui/react-tooltip'
import { PickerContainer } from './picker-container'
import { CircleHelp, Info } from 'lucide-react'

export function FieldHelp({ label, notes, children, side = 'bottom', triggerClassName }: { label: string; notes: string[]; children?: ReactNode; side?: 'top' | 'bottom'; triggerClassName?: string }) {
  const container = useContext(PickerContainer)
  const [open, setOpen] = useState(false)
  if (!notes.length) return null
  return <Tooltip.Provider delayDuration={200}>
    <Tooltip.Root open={open} onOpenChange={setOpen}>
      <Tooltip.Trigger asChild>
        <button type="button" className={triggerClassName ?? (children ? 'cascade-title-help' : 'field-help')} aria-label={label} onClick={event => {
          event.preventDefault()
          setOpen(true)
        }}>
          {children ? <>{children}<CircleHelp size={15} aria-hidden="true" /></> : <Info size={17} aria-hidden="true" />}
        </button>
      </Tooltip.Trigger>
      <Tooltip.Portal container={container}>
        <Tooltip.Content className="activity-tooltip field-help-content" side={side} align="end" sideOffset={6} collisionPadding={12}>
          {notes.map(note => <p key={note}>{note}</p>)}
        </Tooltip.Content>
      </Tooltip.Portal>
    </Tooltip.Root>
  </Tooltip.Provider>
}
