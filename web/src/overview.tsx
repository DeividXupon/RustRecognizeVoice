import {
  Activity,
  AudioLines,
  Bot,
  ChevronRight,
  CircleAlert,
  Cloud,
  MessagesSquare,
  Mic,
  Speech,
} from 'lucide-react'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from './ui/card'
import type { Labels, Settings, Snapshot } from './api'

type Props = { live: Snapshot; settings: Settings | null; t: Labels }

function Conversation({ live, t }: Pick<Props, 'live' | 't'>) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t.conversation}</CardTitle>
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
  )
}

function MicrophoneChart({ live, t }: Pick<Props, 'live' | 't'>) {
  const samples = live.levels ?? []
  const bars: (number | null)[] = [
    ...Array(Math.max(0, 12 - samples.length)).fill(null),
    ...samples,
  ]
  return (
    <Card>
      <CardHeader>
        <CardTitle>{t.mic}</CardTitle>
        <CardDescription>{t.signal}</CardDescription>
      </CardHeader>
      <CardContent className="chart-content">
        <div className="chart" role="img" aria-label={t.signal + ' (dBFS)'}>
          <div className="y-axis">
            {[0, -20, -40, -60, -80].map((db) => (
              <span key={db}>{db} dB</span>
            ))}
          </div>
          <div className="plot">
            {bars.map((db, i) => (
              <div
                key={i}
                className="bar-slot"
                title={db === null ? undefined : db + ' dBFS'}
              >
                {db !== null && (
                  <span
                    style={{
                      height:
                        Math.max(1, Math.min(100, (db + 80) * 1.25)) + '%',
                    }}
                  />
                )}
              </div>
            ))}
            {bars.every((value) => value === null) && (
              <small className="no-signal">{t.noSignal}</small>
            )}
          </div>
          <div className="x-axis">
            <span>−12 s</span>
            <span>−8 s</span>
            <span>−4 s</span>
            <span>{t.now}</span>
          </div>
        </div>
      </CardContent>
    </Card>
  )
}

export function Overview({
  live,
  settings,
  t,
  conversation,
}: Props & { conversation: boolean }) {
  const recognizer =
    ({ google: 'Google', elevenlabs: 'ElevenLabs' } as Record<string, string>)[
      settings?.values.stt ?? ''
    ] ?? t.none
  const metrics = [
    { label: t.phase, value: t[live.phase], hint: t.session, icon: Activity },
    {
      label: t.service,
      value: live.service || t.none,
      hint: t.local,
      icon: AudioLines,
    },
    {
      label: t.transcription,
      value: recognizer,
      hint: t.transcriptNote,
      icon: Mic,
    },
    {
      label: t.turns,
      value: String(live.turns.length),
      hint: t.turnNote,
      icon: MessagesSquare,
    },
  ]
  const rows = [
    {
      icon: Mic,
      label: t.transcription,
      service: recognizer,
      href: '#services',
    },
    { icon: Bot, label: t.replies, service: 'Gemini', href: '#google' },
    {
      icon: Speech,
      label: t.synthesis,
      service: 'ElevenLabs',
      href: '#services',
    },
    {
      icon: Cloud,
      label: t.google,
      service: settings
        ? settings.google_configured
          ? t.connected
          : t.unconnected
        : t.none,
      href: '#google',
    },
  ]
  return (
    <div className="stack">
      {live.failure && (
        <section className="issue">
          <CircleAlert size={18} />
          <div>
            <strong>{t.failure}</strong>
            <p>{live.failure}</p>
          </div>
        </section>
      )}
      {conversation ? (
        <Conversation live={live} t={t} />
      ) : (
        <>
          <div className="stats">
            {metrics.map(({ label, value, hint, icon: Icon }) => (
              <Card key={label}>
                <CardHeader className="metric-header">
                  <CardTitle>{label}</CardTitle>
                  <Icon size={16} />
                </CardHeader>
                <CardContent>
                  <div className="metric">{value}</div>
                  <div className="metric-hint">{hint}</div>
                </CardContent>
              </Card>
            ))}
          </div>
          <div className="detail-grid">
            <MicrophoneChart live={live} t={t} />
            <Card>
              <CardHeader>
                <CardTitle>{t.integrations}</CardTitle>
              </CardHeader>
              <CardContent className="service-rows">
                {rows.map(({ icon: Icon, label, service, href }) => (
                  <a href={href} key={label}>
                    <span className="avatar">
                      <Icon size={17} />
                    </span>
                    <span>
                      <b>{label}</b>
                      <small>{service}</small>
                    </span>
                    <ChevronRight size={15} />
                  </a>
                ))}
              </CardContent>
            </Card>
          </div>
          {live.turns.length > 0 && <Conversation live={live} t={t} />}
        </>
      )}
    </div>
  )
}
