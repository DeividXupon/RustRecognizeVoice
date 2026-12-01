const logos = {
  baidu: 'baidu-color',
  claude: 'claude-color',
  cohere: 'cohere-color',
  deepseek: 'deepseek-color',
  elevenlabs: 'elevenlabs',
  exa: 'exa-color',
  gemini: 'gemini-color',
  google: 'google-color',
  groq: 'groq',
  kilo: 'kilocode',
  meta: 'meta-color',
  minimax: 'minimax-color',
  mistral: 'mistral-color',
  moonshot: 'moonshot',
  nvidia: 'nvidia-color',
  openai: 'openai',
  openrouter: 'openrouter',
  qwen: 'qwen-color',
  searxng: 'searxng-color',
  xai: 'xai',
  zai: 'zai',
}

type Brand = keyof typeof logos

const publishers = new Map<string, Brand>([
  ['alibaba', 'qwen'], ['anthropic', 'claude'], ['baidu', 'baidu'],
  ['cohere', 'cohere'], ['deepseek', 'deepseek'], ['google', 'google'],
  ['kilo-auto', 'kilo'], ['meta-llama', 'meta'], ['meta-models', 'meta'],
  ['minimax', 'minimax'], ['mistralai', 'mistral'], ['moonshotai', 'moonshot'],
  ['nvidia', 'nvidia'], ['openai', 'openai'], ['openrouter', 'openrouter'],
  ['qwen', 'qwen'], ['x-ai', 'xai'], ['z-ai', 'zai'],
])

export function modelBrand(id: string): Brand | undefined {
  const model = id.trim().toLowerCase().replace(/^models\//, '')
  if (/^(google\/)?gemini-/.test(model)) return 'gemini'
  if (model.includes('/')) return publishers.get(model.split('/', 1)[0])
  if (model.startsWith('gemma-')) return 'google'
  if (model.startsWith('llama-')) return 'meta'
  if (model.startsWith('claude-')) return 'claude'
  if (model.startsWith('gpt-')) return 'openai'
  return undefined
}

export function ProviderIcon({ brand, fallbackLabel }: { brand?: string; fallbackLabel?: string }) {
  if (!brand || !Object.hasOwn(logos, brand)) return fallbackLabel ?? null
  const name = logos[brand as Brand]
  const monochrome = name.endsWith('-color') ? '' : ' provider-icon-mono'
  return <img className={'provider-icon' + monochrome} data-brand={brand} src={`/provider-icons/${name}.svg`}
    alt="" width={16} height={16} />
}
