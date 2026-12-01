import { ExternalLink } from 'lucide-react'
import type { Capability, Labels } from './api'
import { buttonVariants } from './ui/button'

type Project = { name: string; url: string }
type ProjectService = Capability | 'research'

const transcription = 'https://elevenlabs.io/docs/overview/capabilities/speech-to-text'
const writingProjects = {
  claude: { name: 'Claude', url: 'https://platform.claude.com/docs/en/build-with-claude/streaming' },
  openai: { name: 'OpenAI', url: 'https://developers.openai.com/api/docs/quickstart' },
  gemini: { name: 'Gemini', url: 'https://cloud.google.com/ai/gemini' },
  kilo: { name: 'Kilo Gateway', url: 'https://kilo.ai/gateway' },
}
const projects: Record<ProjectService, Record<string, Project>> = {
  llm: writingProjects,
  research: {
    claude: { name: 'Claude', url: 'https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool' },
    openai: { name: 'OpenAI', url: 'https://developers.openai.com/api/docs/guides/tools-web-search' },
    ddgs: { name: 'DDGS', url: 'https://github.com/deedy5/ddgs' },
    searxng: { name: 'SearXNG', url: 'https://docs.searxng.org/' },
    exa: { name: 'Exa', url: 'https://exa.ai/' },
  },
  router: {
    ...writingProjects,
    claude: { name: 'Claude', url: 'https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview' },
    openai: { name: 'OpenAI', url: 'https://developers.openai.com/api/docs/guides/function-calling' },
    groq: { name: 'Groq', url: 'https://console.groq.com/docs/overview' },
    openrouter: { name: 'OpenRouter', url: 'https://openrouter.ai/' },
  },
  stt: {
    openai: { name: 'OpenAI', url: 'https://developers.openai.com/api/docs/guides/speech-to-text' },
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
    openai: { name: 'OpenAI', url: 'https://developers.openai.com/api/docs/guides/audio' },
    elevenlabs: { name: 'ElevenLabs', url: 'https://elevenlabs.io/docs/overview/capabilities/text-to-speech' },
    piper: { name: 'Piper', url: 'https://github.com/OHF-Voice/piper1-gpl' },
  },
}

export function ProjectLink({ service, provider, t }: { service: ProjectService; provider: string; t: Labels }) {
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
