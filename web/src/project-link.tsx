import { ExternalLink } from 'lucide-react'
import type { Capability, Labels } from './api'
import { buttonVariants } from './ui/button'

type Project = { name: string; url: string }

const transcription = 'https://elevenlabs.io/docs/overview/capabilities/speech-to-text'
const writingProjects = {
  gemini: { name: 'Gemini', url: 'https://cloud.google.com/ai/gemini' },
  kilo: { name: 'Kilo Gateway', url: 'https://kilo.ai/gateway' },
}
const projects: Record<Capability, Record<string, Project>> = {
  llm: writingProjects,
  router: {
    ...writingProjects,
    groq: { name: 'Groq', url: 'https://console.groq.com/docs/overview' },
    openrouter: { name: 'OpenRouter', url: 'https://openrouter.ai/' },
  },
  stt: {
    elevenlabs: { name: 'ElevenLabs', url: transcription },
    google: { name: 'Google Cloud Speech-to-Text', url: 'https://cloud.google.com/speech-to-text' },
    groq: { name: 'Groq Whisper', url: 'https://console.groq.com/docs/speech-to-text' },
    uncloseai: { name: 'Parakeet V3', url: 'https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3' },
  },
  speaker_identification: {
    elevenlabs: { name: 'ElevenLabs', url: transcription + '#speaker-names' },
    sherpa_onnx: { name: 'Sherpa-ONNX', url: 'https://github.com/k2-fsa/sherpa-onnx' },
  },
  tts: {
    elevenlabs: { name: 'ElevenLabs', url: 'https://elevenlabs.io/docs/overview/capabilities/text-to-speech' },
    piper: { name: 'Piper', url: 'https://github.com/OHF-Voice/piper1-gpl' },
  },
}

export function ProjectLink({ service, provider, t }: { service: Capability; provider: string; t: Labels }) {
  const project = projects[service][provider]
  if (!project) return null
  const tag = service === 'router' || service === 'llm'
  const description = t.openProject.replace('{name}', project.name)
  return <a href={project.url} target="_blank" rel="noopener noreferrer" title={description} aria-label={description}
    className={tag ? 'provider-project-tag picker-option-tag' : buttonVariants({ variant: 'outline', size: 'icon', className: 'voice-project-link' })}>
    {tag && t.viewProject}
    <ExternalLink size={tag ? 12 : 16} aria-hidden="true" />
  </a>
}
