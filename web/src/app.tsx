import { useCallback, useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { currentPage, Navigation } from './navigation'
import { Overview } from './overview'
import { Agenda, ConversationView, People } from './household'
import { Personalities } from './personalities'
import { WakeModels } from './wake-models'
import { AudioCues } from './audio-cues'
import { Sessions } from './sessions'
import { Timeline, TurnView } from './timeline'
import { Main } from './ui/main'
import { Card, CardContent } from './ui/card'
import { Button } from './ui/button'
import { catalog, readSettings, type Snapshot, type Settings } from './api'
import { SettingsForm, SettingsHistory } from './settings'
import { GoogleAccount } from './google-account'
import './style.css'

const settingsLayout = {
  services: 'services-page',
  prefs: 'preferences-page',
  google: 'google-page',
}

function decodeTurn(value: string) {
  try { return decodeURIComponent(value) } catch { return '' }
}

function App() {
  const [route, setRoute] = useState(() => location.hash)
  const page = currentPage(route)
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
      setRoute(location.hash)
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
  const turnId = page === 'timeline' && route.startsWith('#timeline/')
    ? decodeTurn(route.slice('#timeline/'.length))
    : ''
  const zone = settings?.values.timezone
  const overview = page === 'activity'
  const setup = page === 'services' || page === 'prefs' || page === 'google'
  useEffect(() => {
    if (setup) refresh()
  }, [setup, page, live.apply, refresh])
  return (
    <div className={'shell' + (collapsed ? ' collapsed' : '')}>
      <Navigation
        page={page}
        t={t}
        online={online}
        onToggle={() => setCollapsed(!collapsed)}
      />
      <Main>
        {page === 'timeline' && !turnId ? <h1 className="sr-only">{t.timeline}</h1> : (
          <div className="page-title">
            <h1>{turnId ? t.turnDetails : overview ? t.overview : t[page]}</h1>
            {overview && <Button asChild size="sm"><a href="#timeline">{t.timeline}</a></Button>}
          </div>
        )}
        {live.apply && live.apply !== 'idle' && <p className="notice" role="status">{t[live.apply]}</p>}
        {overview && <Overview live={live} t={t} zone={zone} />}
        {page === 'timeline' && (turnId ? <TurnView id={turnId} t={t} zone={zone} /> : <Timeline t={t} zone={zone} />)}
        {page === 'conversation' && <ConversationView live={live} t={t} zone={zone} />}
        {page === 'sessions' && <Sessions t={t} zone={zone} />}
        {page === 'agenda' && <Agenda t={t} zone={zone} />}
        {page === 'personality' && <Personalities t={t} />}
        {page === 'wake' && <WakeModels t={t} />}
        {page === 'audioCues' && <AudioCues t={t} />}
        {page === 'people' && <People t={t} zone={zone} />}
        {setup && (failed || !settings ? (
          <Card><CardContent><p>{failed ? t.load_failed : t.loading}</p>
            {failed && <Button onClick={refresh}>{t.retry}</Button>}
          </CardContent></Card>
        ) : (
          <div className={'stack ' + settingsLayout[page]}>
            {page === 'google' ? <GoogleAccount settings={settings} t={t} reload={reload} />
              : <SettingsForm key={page} area={page} settings={settings} t={t} reload={reload} />}
            <SettingsHistory settings={settings} t={t} zone={zone} collapsible={page === 'prefs' || page === 'google'} />
          </div>
        ))}
      </Main>
    </div>
  )
}
createRoot(document.getElementById('root')!).render(<App />)
