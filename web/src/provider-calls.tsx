import type { ReactNode } from 'react'
import { ChevronDown } from 'lucide-react'
import { label, timestamp, type Labels, type Provider } from './api'
import { Status, TimeValue } from './observe'
import { Card, CardContent, CardHeader, CardTitle } from './ui/card'

const jsonTokens = /("(?:[^"\\]|\\.)*")(:)?|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)|true|false|null/g

/** Color tokens in pretty-printed JSON while preserving its copyable text. */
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

export function ProviderCalls({ calls, t, zone }: { calls: Provider[]; t: Labels; zone?: string }) {
  return (
    <Card>
      <CardHeader><CardTitle>{t.providersTitle}</CardTitle></CardHeader>
      <CardContent className="provider-calls">
        <div className="provider-summary provider-columns" aria-hidden="true">
          <span>{t.providerName}</span><span>{t.category}</span><span>{t.result}</span>
          <span>{t.elapsed}</span><span>{t.usage}</span><span />
        </div>
        <ul>
          {calls.map((call) => <li key={call.id}>
            <details className="provider-call">
              <summary className="provider-summary">
                <span className="provider-name"><strong>{call.provider}</strong>{call.model && <small>{call.model}</small>}</span>
                <span className="provider-category">{label(t, call.capability)}</span>
                <span className="provider-result"><Status value={call.outcome} t={t} /></span>
                <span className="provider-time"><TimeValue ms={call.duration_ms} /></span>
                <span className={'provider-usage' + (call.usage ? '' : ' provider-usage-empty')}>{call.usage
                  ? Object.entries(call.usage).map(([key, count]) => <small key={key}>{label(t, key)} {count}</small>)
                  : t.none}</span>
                <ChevronDown size={17} className="provider-chevron" aria-hidden="true" />
              </summary>
              <ProviderCallDetails call={call} t={t} zone={zone} />
            </details>
          </li>)}
        </ul>
      </CardContent>
    </Card>
  )
}

function ProviderCallDetails({ call, t, zone }: { call: Provider; t: Labels; zone?: string }) {
  const response = call.diagnostics?.response
  const operation = call.diagnostics?.operation
  const localError = call.diagnostics?.local_error
  const hasBody = response != null && Object.hasOwn(response, 'body')
  const jsonTitle = hasBody
    ? (call.outcome === 'error' && typeof response.body === 'string' ? t.providerResponseText : t.providerResponseJson)
    : t.providerRecordJson
  const descriptions: Readonly<Record<string, string>> = t.providerOperations
  const reasons: Readonly<Record<string, string>> = t.providerReasons
  const json = hasBody ? (call.outcome === 'error' ? response.body : response) : {
    provider: call.provider,
    model: call.model,
    operation,
    outcome: call.outcome,
    duration_ms: call.duration_ms,
    error_code: call.error_code,
    local_error: localError,
    usage: call.usage,
    response,
  }
  return (
    <div className="provider-detail">
      <dl>
        {call.occurred_at != null && <div><dt>{t.when}</dt><dd>{timestamp(call.occurred_at, zone)}</dd></div>}
        {operation && <div><dt>{t.providerOperation}</dt><dd>{descriptions[operation] ?? operation}</dd></div>}
        {call.error_code && <div className="provider-internal"><dt>{t.providerInternalCode}</dt><dd><code>{call.error_code}</code></dd></div>}
      </dl>
      {localError && <div className="provider-response"><h3>{t.providerLocalError}</h3><p>{localError}</p></div>}
      {response ? (
        <div className="provider-response">
          <h3>{t.providerResponse}</h3>
          {response.reason && <p>{reasons[response.reason] ?? t.providerResponseUnknown}</p>}
          <dl>
            {response.http_status != null && <div><dt>{t.providerHttpStatus}</dt><dd><code>{response.http_status}</code></dd></div>}
            {response.provider_code != null && <div><dt>{t.providerErrorCode}</dt><dd><code>{response.provider_code}</code></dd></div>}
            {response.retry_after_s != null && <div><dt>{t.providerRetryAfter}</dt><dd>{response.retry_after_s} s</dd></div>}
            {response.transport_error && <div><dt>{t.providerTransportError}</dt><dd><code>{response.transport_error}</code></dd></div>}
          </dl>
          {response.transport_message && <p>{response.transport_message}</p>}
          {response.truncated && <p>{t.providerResponseTruncated}</p>}
        </div>
      ) : call.outcome === 'error' && !localError && <p className="provider-no-detail">{t.providerNoResponse}</p>}
      <div className="provider-json">
        <h3>{jsonTitle}</h3>
        <pre tabIndex={0} aria-label={jsonTitle}>
          <code>{typeof json === 'string' ? json : highlightJson(JSON.stringify(json, null, 2) ?? '')}</code>
        </pre>
      </div>
    </div>
  )
}
