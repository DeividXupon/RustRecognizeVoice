import { useEffect, useRef, useState, type FormEvent } from 'react'
import { CheckCircle2, ExternalLink, FolderOpen, LockKeyhole } from 'lucide-react'
import { message, post, read } from './api'
import { ProviderIcon } from './provider-icon'
import { SettingsForm, type SettingsFormProps } from './settings'
import { Button } from './ui/button'
import { Input } from './ui/input'

type Consent = { url: string; flow: string }
type Operation = 'start' | 'install' | 'finish' | 'cancel'
type Installation = { status: 'idle' | 'installing' | 'ready' | 'failed' }

export function GoogleAccount({ settings, reload, t }: SettingsFormProps) {
  const [flow, setFlow] = useState<Consent | null>(null)
  const [accountRevision, setAccountRevision] = useState(0)
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState<Operation | null>(null)
  const [notice, setNotice] = useState<{ error: boolean; text: string } | null>(null)
  const consentLink = useRef<HTMLAnchorElement>(null)
  const startButton = useRef<HTMLButtonElement>(null)
  const previousFlow = useRef<Consent | null>(null)
  const accountForm = useRef<HTMLFormElement>(null)
  const installDialog = useRef<HTMLDialogElement>(null)
  const installation = useRef<AbortController | null>(null)
  const connected = settings.google_configured
  const locked = settings.locked.includes('google')

  useEffect(() => () => installation.current?.abort(), [])

  useEffect(() => {
    if (busy || flow === previousFlow.current) return
    const focused = document.activeElement
    if (focused === document.body || accountForm.current?.contains(focused)) {
      if (flow) consentLink.current?.focus()
      else if (previousFlow.current) startButton.current?.focus()
    }
    previousFlow.current = flow
  }, [flow, busy])

  async function beginAuthorization() {
    const result = await post<Consent>('google/start', {})
    const url = new URL(result.url)
    if (url.protocol !== 'https:' || url.origin !== 'https://accounts.google.com') throw new Error('google_failed')
    setFlow(result)
  }

  async function authorize(event: FormEvent) {
    event.preventDefault()
    if (locked || busy) return
    setBusy(flow ? 'finish' : 'start')
    setNotice(null)
    try {
      if (!flow) {
        await beginAuthorization()
      } else {
        await post('google/finish', { flow: flow.flow, code: code.trim() })
        setCode('')
        await reload()
        setAccountRevision(revision => revision + 1)
        setFlow(null)
        setNotice({ error: false, text: t.submitted })
      }
    } catch (error) {
      setCode('')
      setFlow(null)
      if (error instanceof Error && error.message === 'google_install_required') {
        installDialog.current?.showModal()
      } else {
        setNotice({ error: true, text: message(error, t) })
      }
    } finally {
      setBusy(null)
    }
  }

  async function install() {
    if (locked || busy) return
    const controller = new AbortController()
    installation.current = controller
    installDialog.current?.close()
    setBusy('install')
    setNotice(null)
    try {
      let result = await post<Installation>('google/install', { consent: 'yes' })
      while (result.status === 'installing' && !controller.signal.aborted) {
        await new Promise(resolve => window.setTimeout(resolve, 1000))
        result = await read<Installation>('google/install', controller.signal)
      }
      if (controller.signal.aborted) return
      if (result.status !== 'ready') throw new Error('google_install_failed')
      setBusy('start')
      await beginAuthorization()
    } catch (error) {
      if (!controller.signal.aborted) setNotice({ error: true, text: message(error, t) })
    } finally {
      installation.current = null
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
          <Button ref={startButton} disabled={!!busy} aria-haspopup="dialog" variant={connected ? 'outline' : 'default'}>
            {busy === 'start' ? t.opening : connected ? t.googleReconnect : t.connect}
          </Button>
        )}
        {busy === 'install' && <p className="google-feedback" role="status">{t.googleInstalling}</p>}
        {notice && <p className="google-feedback" role={notice.error ? 'alert' : 'status'}>
          {!notice.error && <CheckCircle2 size={16} aria-hidden="true" />}{notice.text}
        </p>}
      </form>
      <dialog ref={installDialog} className="google-install-dialog" aria-labelledby="google-install-title"
        aria-describedby="google-install-hint" onClose={() => startButton.current?.focus()}>
        <h2 id="google-install-title">{t.googleInstallTitle}</h2>
        <p id="google-install-hint">{t.googleInstallHint}</p>
        <div className="actions">
          <Button type="button" variant="outline" autoFocus onClick={() => installDialog.current?.close()}>{t.cancel}</Button>
          <Button type="button" onClick={install}>{t.googleInstallConfirm}</Button>
        </div>
      </dialog>
    </section>
    <section className="google-panel" aria-labelledby="google-project-title">
      <header>
        <span className="google-icon"><FolderOpen size={20} aria-hidden="true" /></span>
        <h2 id="google-project-title">{t.googleCloudProject}</h2>
      </header>
      <p className="google-intro">{t.googleProjectHint}</p>
      <SettingsForm area="google" settings={settings} t={t} reload={reload} googleAccountRevision={accountRevision} />
    </section>
  </div>
}
