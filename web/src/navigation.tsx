import { useEffect, useRef, useState } from 'react'
import {
  Activity,
  AudioWaveform,
  Volume2,
  AudioLines,
  CalendarDays,
  Users,
  Check,
  Cloud,
  History,
  LayoutDashboard,
  MessagesSquare,
  Drama,
  Monitor,
  Moon,
  PanelLeft,
  Search,
  Settings2,
  SlidersHorizontal,
  Speech,
  Sun,
  X,
} from 'lucide-react'
import type { Labels } from './api'
import { Button } from './ui/button'

const entries = [
  { id: 'activity', label: 'dashboard', icon: LayoutDashboard },
  { id: 'timeline', label: 'timeline', icon: Activity },
  { id: 'conversation', label: 'conversation', icon: MessagesSquare },
  { id: 'sessions', label: 'sessions', icon: History },
  { id: 'agenda', label: 'agenda', icon: CalendarDays },
  { id: 'people', label: 'people', icon: Users },
  { id: 'wake', label: 'wake', icon: AudioWaveform },
  { id: 'audioCues', label: 'audioCues', icon: Volume2 },
  { id: 'services', label: 'services', icon: Speech },
  { id: 'personality', label: 'personality', icon: Drama },
  { id: 'google', label: 'google', icon: Cloud },
  { id: 'prefs', label: 'prefs', icon: SlidersHorizontal },
] as const
export type Page = (typeof entries)[number]['id']
export function currentPage(hash: string): Page {
  const id = hash.slice(1).split('/')[0]
  if (id === 'websearch') return 'services'
  return entries.find((e) => e.id === id)?.id ?? 'activity'
}
type NavProps = { page: Page; t: Labels; online: boolean; onToggle: () => void }

export function Navigation({ page, t, online, onToggle }: NavProps) {
  const search = useRef<HTMLDialogElement>(null)
  const menu = useRef<HTMLDialogElement>(null)
  const [query, setQuery] = useState('')
  const [dark, setDark] = useState(
    () => localStorage.getItem('xupon-theme') === 'dark',
  )
  useEffect(() => {
    document.documentElement.classList.toggle('dark', dark)
    localStorage.setItem('xupon-theme', dark ? 'dark' : 'light')
  }, [dark])
  useEffect(() => {
    const shortcut = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        menu.current?.close()
        search.current?.showModal()
      }
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [])
  const link = (entry: (typeof entries)[number]) => (
    <a
      key={entry.id}
      href={'#' + entry.id}
      aria-current={page === entry.id ? 'page' : undefined}
      title={t[entry.label]}
      onClick={() => menu.current?.close()}
    >
      <entry.icon size={17} />
      <span>{t[entry.label]}</span>
    </a>
  )
  const side = (
    <>
      <a
        className="brand"
        href="#activity"
        onClick={() => menu.current?.close()}
      >
        <i>
          <AudioLines size={19} />
        </i>
        <span>
          <b>Xupon</b>
          <small>{t.local}</small>
        </span>
      </a>
      <nav className="side-nav">
        <p>{t.general}</p>
        {entries.slice(0, 6).map(link)}
        <p>{t.setup}</p>
        {entries.slice(6).map(link)}
      </nav>
      <div className="host">
        <i className="avatar">
          <Monitor size={17} />
        </i>
        <span>
          <b>{t.network}</b>
          <small>{location.host}</small>
        </span>
      </div>
    </>
  )
  const results = entries.filter((e) =>
    t[e.label].toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()),
  )
  return (
    <>
      <aside className="desktop-side">{side}</aside>
      <header className="toolbar">
        <button
          className="icon-btn trigger"
          aria-label={t.menu}
          title={t.menu}
          onClick={() => {
            if (window.matchMedia('(max-width: 767px)').matches)
              menu.current?.showModal()
            else onToggle()
          }}
        >
          <PanelLeft size={16} />
        </button>
        <nav className="top-nav">
          <a
            className={
              page === 'activity' || page === 'conversation' ? 'selected' : ''
            }
            href="#activity"
          >
            {t.overview}
          </a>
          <a className={page === 'timeline' ? 'selected' : ''} href="#timeline">
            {t.timeline}
          </a>
          <a className={page === 'prefs' ? 'selected' : ''} href="#prefs">
            {t.prefs}
          </a>
        </nav>
        <button
          className="search-btn"
          onClick={() => search.current?.showModal()}
        >
          <Search size={15} />
          <span>{t.search}</span>
          <kbd>Ctrl K</kbd>
        </button>
        <button
          className="icon-btn"
          aria-label={t.theme}
          title={t.theme}
          onClick={() => setDark(!dark)}
        >
          {dark ? <Moon size={17} /> : <Sun size={17} />}
        </button>
        <a
          className="icon-btn settings-icon"
          aria-label={t.prefs}
          title={t.prefs}
          href="#prefs"
        >
          <Settings2 size={17} />
        </a>
        <span className={'connection ' + (online ? 'connected' : '')}>
          <i />
          {online ? t.online : t.offline}
        </span>
      </header>
      <dialog
        ref={menu}
        className="drawer"
        aria-label={t.menu}
        onClick={(e) => {
          if (e.target === menu.current) menu.current.close()
        }}
      >
        <div className="drawer-inner">
          {side}
          <button
            className="drawer-close icon-btn"
            aria-label={t.close}
            onClick={() => menu.current?.close()}
          >
            <X size={17} />
          </button>
        </div>
      </dialog>
      <dialog
        className="palette"
        ref={search}
        aria-label={t.search}
        onClose={() => setQuery('')}
        onClick={(e) => {
          if (e.target === search.current) search.current.close()
        }}
      >
        <div className="palette-inner">
          <div className="search-input">
            <Search size={18} />
            <input
              autoFocus
              aria-label={t.search}
              placeholder={t.search}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && results.length) {
                  location.hash = results[0].id
                  search.current?.close()
                }
              }}
            />
            <Button
              variant="ghost"
              size="icon"
              aria-label={t.close}
              onClick={() => search.current?.close()}
            >
              <X size={16} />
            </Button>
          </div>
          <div className="results">
            {results.map((e) => (
              <a
                href={'#' + e.id}
                key={e.id}
                onClick={() => search.current?.close()}
              >
                <e.icon size={17} />
                {t[e.label]}
                {e.id === page && <Check size={15} />}
              </a>
            ))}
            {!results.length && <p>{t.noResults}</p>}
          </div>
        </div>
      </dialog>
    </>
  )
}
