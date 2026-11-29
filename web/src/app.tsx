import { useCallback, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { currentPage, Navigation } from './navigation'
import { Overview } from './overview'
import { Main } from './ui/main'
import { Card, CardContent } from './ui/card'
import { Button } from './ui/button'
import { catalog, readSettings, type Snapshot, type Settings } from './api'
import { GoogleAccount, SettingsForm } from './settings'
import './style.css'

function App() {
  const [page, setPage] = useState(currentPage)
  const [collapsed, setCollapsed] = useState(false)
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
  const activity = page === 'activity' || page === 'conversation'
  return (
    <div className={'shell' + (collapsed ? ' collapsed' : '')}>
      <Navigation
        page={page}
        t={t}
        online={online}
        onToggle={() => setCollapsed(!collapsed)}
      />
      <Main>
        <div className="page-title">
          <h1>{activity ? t.dashboard : t[page]}</h1>
          {activity && (
            <Button asChild size="sm">
              <a href="#services">{t.configure}</a>
            </Button>
          )}
        </div>
        {activity && (
          <nav className="view-tabs" aria-label={t.dashboard}>
            <a
              href="#activity"
              aria-current={page === 'activity' ? 'page' : undefined}
            >
              {t.overview}
            </a>
            <a
              href="#conversation"
              aria-current={page === 'conversation' ? 'page' : undefined}
            >
              {t.conversation}
            </a>
          </nav>
        )}
        {live.apply && live.apply !== 'idle' && (
          <p className="notice" role="status">
            {t[live.apply]}
          </p>
        )}
        {activity ? (
          <Overview
            live={live}
            settings={settings}
            t={t}
            conversation={page === 'conversation'}
          />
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
  )
}
createRoot(document.getElementById('root')!).render(<App />)
