import type { ReactNode } from 'react'

const jsonTokens = /("(?:[^"\\]|\\.)*")(:)?|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)|true|false|null/g

/** Color pretty-printed JSON without changing the copied text. */
function highlightJson(source: string): ReactNode[] {
  const parts: ReactNode[] = []
  let end = 0
  for (const match of source.matchAll(jsonTokens)) {
    const [token, quoted, colon, number] = match
    const kind = colon ? 'key' : quoted ? 'string' : number ? 'number' : 'literal'
    const value = quoted ?? token
    parts.push(source.slice(end, match.index))
    parts.push(<span key={match.index} className={'json-' + kind}>{value}</span>)
    end = match.index + value.length
  }
  parts.push(source.slice(end))
  return parts
}

export function JsonPreview({ value, label, plainText = false }: { value: unknown; label: string; plainText?: boolean }) {
  return <pre className="json-preview" tabIndex={0} aria-label={label}>
    <code>{plainText && typeof value === 'string' ? value : highlightJson(JSON.stringify(value, null, 2) ?? '')}</code>
  </pre>
}
