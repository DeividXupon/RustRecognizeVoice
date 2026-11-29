import { useCallback, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import {
  Activity,
  AudioLines,
  CircleAlert,
  Cloud,
  MessagesSquare,
  SlidersHorizontal,
  Speech,
  Waves,
} from 'lucide-react'
import { Main } from './ui/main'
import { Card, CardContent, CardHeader, CardTitle } from './ui/card'
import { Button } from './ui/button'
import {
  catalog,
  readSettings,
  type Snapshot,
  type Settings,
  type Labels,
} from './api'
import { GoogleAccount, SettingsForm } from './settings'
import './style.css'

const pages = [
  ['activity', Activity],
  ['services', Speech],
  ['google', Cloud],
  ['prefs', SlidersHorizontal],
] as const
type Page = (typeof pages)[number][0]
function currentPage(): Page {
  return pages.find(([id]) => id === location.hash.slice(1))?.[0] ?? 'activity'
}
function ActivityView({ live, t }: { live: Snapshot; t: Labels }) {
  return (
    <div className="stack">
      <div className="stats">
        <Card>
          <CardContent>
            <p className="metric-label">
              <AudioLines />
              {t.phase}
            </p>
            <p className="metric">{t[live.phase] ?? t.starting}</p>
          </CardContent>
        </Card>
        <Card>
          <CardContent>
            <p className="metric-label">
              <Cloud />
              {t.service}
            </p>
            <p className="metric">{live.service || t.none}</p>
          </CardContent>
        </Card>
      </div>
      {live.failure && (
        <section className="issue">
          <CircleAlert />
          <div>
            <strong>{t.failure}</strong>
            <p>{live.failure}</p>
          </div>
        </section>
      )}
      <Card>
        <CardHeader>
          <CardTitle>
            <span className="heading-icon">
              <MessagesSquare />
              {t.conversation}
            </span>
          </CardTitle>
        </CardHeader>
        <CardContent>
          {live.turns.length === 0 ? (
            <p className="empty">{t.empty}</p>
          ) : (
            <div className="thread">
              {live.turns.map((turn, index) => (
                <div className="turn" key={index}>
                  {turn.user && (
                    <div className="message">
                      <strong>{t.you}</strong>
                      <p>{turn.user}</p>
                    </div>
                  )}
                  {turn.assistant && (
                    <div className="message assistant">
                      <strong>Xupon</strong>
                      <p>{turn.assistant}</p>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  )
}
function App() {
  const [page, setPage] = useState(currentPage)
  const [settings, setSettings] = useState<Settings | null>(null)
  const [failed, setFailed] = useState(false)
  const [online, setOnline] = useState(false)
  const [live, setLive] = useState<Snapshot>({
    phase: 'starting',
    apply: 'idle',
    service: '',
    failure: '',
    turns: [],
  })
  const t = catalog(settings?.values.ui_language || navigator.language)
  const reload = useCallback(async () => {
    const data = await readSettings()
    setSettings(data)
    setFailed(false)
  }, [])
  const refresh = useCallback(() => {
    void reload().catch(() => setFailed(true))
  }, [reload])
  useEffect(() => {
    refresh()
    const source = new EventSource('/api/events')
    source.onopen = () => setOnline(true)
    source.onerror = () => setOnline(false)
    source.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data)
        if (Array.isArray(data.turns)) setLive(data)
      } catch {
        setOnline(false)
      }
    }
    function navigate() {
      setPage(currentPage())
    }
    window.addEventListener('hashchange', navigate)
    return () => {
      source.close()
      window.removeEventListener('hashchange', navigate)
    }
  }, [refresh])
  useEffect(() => {
    document.documentElement.lang =
      settings?.values.ui_language || navigator.language
    document.title = t[page] + ' · Xupon'
  }, [settings, t, page])
  return (
    <div className="shell">
      <aside>
        <div className="brand">
          <span className="mark">
            <Waves size={23} />
          </span>
          <div>
            <b>Xupon</b>
            <p>{t.local}</p>
          </div>
        </div>
        <nav>
          {pages.map(([id, Icon]) => (
            <a
              key={id}
              href={'#' + id}
              aria-current={page === id ? 'page' : undefined}
            >
              <Icon size={18} />
              {t[id]}
            </a>
          ))}
        </nav>
      </aside>
      <div className="workspace">
        <header>
          <span>
            Xupon <span className="slash">/</span> {t[page]}
          </span>
          <span className={'connection ' + (online ? 'connected' : '')}>
            <i />
            {online ? t.online : t.offline}
          </span>
        </header>
        <Main>
          <h1>{t[page]}</h1>
          {live.apply && live.apply !== 'idle' && (
            <p className="notice" role="status">
              {t[live.apply]}
            </p>
          )}
          {page === 'activity' ? (
            <ActivityView live={live} t={t} />
          ) : failed || !settings ? (
            <Card>
              <CardContent>
                <p>{failed ? t.load_failed : t.loading}</p>
                {failed && <Button onClick={refresh}>{t.retry}</Button>}
              </CardContent>
            </Card>
          ) : (
            <div className="stack form-column">
              <SettingsForm
                key={page}
                area={page}
                settings={settings}
                t={t}
                reload={reload}
              />
              {page === 'google' && (
                <GoogleAccount settings={settings} t={t} reload={reload} />
              )}
            </div>
          )}
        </Main>
      </div>
    </div>
  )
}
createRoot(document.getElementById('root')!).render(<App />)
