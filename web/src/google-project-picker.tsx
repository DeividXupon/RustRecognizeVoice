import { useEffect, useState } from 'react'
import { read, type Labels } from './api'
import { Button } from './ui/button'
import { Input } from './ui/input'
import { SelectField } from './ui/select'

type Project = { id: string; name: string }
type Catalog = { projects: Project[] } | 'unavailable' | null

export function GoogleProjectPicker({ id, value, disabled, description, onChange, t }: {
  id: string
  value: string
  disabled: boolean
  description?: string
  onChange: (value: string) => void
  t: Labels
}) {
  const [catalog, setCatalog] = useState<Catalog>(null)
  const [manual, setManual] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    void read<{ projects: Project[] }>('google/projects', controller.signal).then(setCatalog).catch(() => {
      if (!controller.signal.aborted) setCatalog('unavailable')
    })
    return () => controller.abort()
  }, [])

  const projects = catalog && catalog !== 'unavailable' ? catalog.projects : []
  const options = projects.map(project => ({
    value: project.id,
    label: project.name,
    detail: project.name === project.id ? undefined : project.id,
  }))
  if (value && !projects.some(project => project.id === value)) {
    options.unshift({ value, label: value, detail: undefined })
  }

  const showList = projects.length > 0 && !manual
  return <>
    {showList
      ? <SelectField id={id} label={t.googleProjectId} description={description} value={value} disabled={disabled}
          options={options} placeholder={t.googleProjectChoose} onChange={onChange} />
      : <Input id={id} value={value} disabled={disabled} aria-describedby={description}
          spellCheck={false} maxLength={256} placeholder={t.googleProjectExample}
          onChange={event => { setManual(true); onChange(event.currentTarget.value) }} />}
    {projects.length > 0
      ? <Button type="button" variant="link" size="sm" className="google-project-mode"
          disabled={disabled} onClick={() => setManual(showList)}>
          {showList ? t.googleProjectManual : t.googleProjectChoose}
        </Button>
      : <small role="status">{catalog === null ? t.googleProjectsLoading
          : catalog === 'unavailable' ? t.google_projects_unavailable : t.googleProjectsEmpty}</small>}
  </>
}
