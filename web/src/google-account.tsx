import { useEffect, useRef, useState, type FormEvent } from 'react'
import { CheckCircle2, ExternalLink, FolderOpen, LockKeyhole } from 'lucide-react'
import { message, post } from './api'
import { ProviderIcon } from './provider-icon'
import { SettingsForm, type SettingsFormProps } from './settings'
import { Button } from './ui/button'
import { Input } from './ui/input'

type Consent = { url: string; flow: string }
type Operation = 'start' | 'finish' | 'cancel'

export function GoogleAccount({ settings, reload, t }: SettingsFormProps) {
  const [flow, setFlow] = useState<Consent | null>(null)
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState<Operation | null>(null)
  const [notice, setNotice] = useState<{ error: boolean; text: string } | null>(null)
  const consentLink = useRef<HTMLAnchorElement>(null)
  const startButton = useRef<HTMLButtonElement>(null)
  const previousFlow = useRef<Consent | null>(null)
  const accountForm = useRef<HTMLFormElement>(null)
  const connected = settings.google_configured
  const locked = settings.locked.includes('google')

  useEffect(() => {
    if (busy || flow === previousFlow.current) return
    const focused = document.activeElement
    if (focused === document.body || accountForm.current?.contains(focused)) {
      if (flow) consentLink.current?.focus()
      else if (previousFlow.current) startButton.current?.focus()
    }
    previousFlow.current = flow
  }, [flow, busy])

  async function authorize(event: FormEvent) {
    event.preventDefault()
    if (locked || busy) return
    setBusy(flow ? 'finish' : 'start')
    setNotice(null)
    try {
      if (!flow) {
        const result = await post<Consent>('google/start', {})
        const url = new URL(result.url)
        if (url.protocol !== 'https:' || url.origin !== 'https://accounts.google.com') throw new Error('google_failed')
        setFlow(result)
      } else {
        await post('google/finish', { flow: flow.flow, code: code.trim() })
        setCode('')
        await reload()
        setFlow(null)
        setNotice({ error: false, text: t.submitted })
      }
    } catch (error) {
      setCode('')
      setFlow(null)
      setNotice({ error: true, text: message(error, t) })
    } finally {
      setBusy(null)
    }
  }

  async function cancel() {
    if (!flow || busy) return
    setBusy('cancel')
    setNotice(null)
    try {
      await post('google/cancel', { flow: flow.flow })
      setCode('')
      setFlow(null)
    } catch (error) {
      setNotice({ error: true, text: message(error, t) })
    } finally {
      setBusy(null)
    }
  }

  return <div className="google-panels">
    <section className="google-panel" aria-labelledby="google-connection-title">
      <header>
        <span className="google-icon google-brand"><ProviderIcon brand="google" /></span>
        <h2 id="google-connection-title">{t.googleConnection}</h2>
        <span className={'status-pill google-state' + (connected ? ' success' : '')}>
          {connected ? t.connected : t.unconnected}
        </span>
      </header>
      <p className="google-intro">{locked ? t.googleManagedAccount : connected ? t.googleConnectedHint : t.googleConnectHint}</p>
      <form className="google-connection-form" ref={accountForm} onSubmit={authorize}>
        {flow && !locked ? <>
          <div className="google-consent">
            <a ref={consentLink} className="auth-link" href={flow.url} target="_blank" rel="noopener noreferrer">
              {t.openGoogle}<ExternalLink size={15} aria-hidden="true" />
            </a>
            <p id="google-code-hint">{t.googleConsentHint}</p>
          </div>
          <div className="setting-field">
            <label htmlFor="google-code">{t.code}</label>
            <Input id="google-code" type="password" autoComplete="off" spellCheck={false} autoCapitalize="none"
              aria-describedby="google-code-hint" maxLength={2048} required disabled={!!busy}
              value={code} onChange={e => setCode(e.target.value)} />
          </div>
          <div className="actions">
            <Button disabled={!!busy || !code.trim()}>{busy === 'finish' ? t.googleConnecting : t.complete}</Button>
            <Button type="button" variant="outline" disabled={!!busy} onClick={cancel}>
              {busy === 'cancel' ? t.googleCancelling : t.cancel}
            </Button>
          </div>
        </> : locked ? (
          <p className="google-lock"><LockKeyhole size={15} aria-hidden="true" />{t.locked}</p>
        ) : (
          <Button ref={startButton} disabled={!!busy} variant={connected ? 'outline' : 'default'}>
            {busy === 'start' ? t.opening : connected ? t.googleReconnect : t.connect}
          </Button>
        )}
        {notice && <p className="google-feedback" role={notice.error ? 'alert' : 'status'}>
          {!notice.error && <CheckCircle2 size={16} aria-hidden="true" />}{notice.text}
        </p>}
      </form>
    </section>
    <section className="google-panel" aria-labelledby="google-project-title">
      <header>
        <span className="google-icon"><FolderOpen size={20} aria-hidden="true" /></span>
        <h2 id="google-project-title">{t.googleCloudProject}</h2>
      </header>
      <p className="google-intro">{t.googleProjectHint}</p>
      <SettingsForm area="google" settings={settings} t={t} reload={reload} />
    </section>
  </div>
}
