// SOLUSDEV-341 (ADR-049): `POST …/design-reports`, the composer's `/report`. The answer is a
// stream of steps (docs/api/kicad-development.md, "Design report"); a malformed frame is dropped.
import { joinUrl } from '../../lib/api/client'
import { DEFAULT_BASE_URL, defaultToken, streamFailure, type ArtifactTransport } from './solApi'
import { toSolArtifact, type SolArtifact } from '../../lib/api/solStream'

export interface ReportDesign {
  readonly name: string
  readonly path: string
  readonly openInKicad: boolean
}

export type ReportEvent =
  | { type: 'progress'; step: number; steps: number; label: string }
  | { type: 'designs'; designs: readonly ReportDesign[] }
  | { type: 'report'; artifact: SolArtifact }
  | { type: 'error'; message: string }

type Data = Record<string, unknown>
const isText = (value: unknown): value is string => typeof value === 'string' && value !== ''

function toDesign(raw: unknown): ReportDesign[] {
  const { name, relative_path: path, open_in_kicad: open } = (raw ?? {}) as Data
  return isText(name) && isText(path) ? [{ name, path, openInKicad: open === true }] : []
}

const READERS: Readonly<Record<string, (data: Data) => ReportEvent | null>> = {
  progress: ({ step, steps, label }) =>
    typeof step === 'number' && typeof steps === 'number' && isText(label)
      ? { type: 'progress', step, steps, label }
      : null,
  designs: ({ designs }) =>
    Array.isArray(designs) ? { type: 'designs', designs: designs.flatMap(toDesign) } : null,
  report: (data) => {
    const artifact = toSolArtifact({ type: 'artifact', data })
    return artifact && { type: 'report', artifact }
  },
  error: ({ message }) => (isText(message) ? { type: 'error', message } : null)
}

export function parseReportFrame(block: string): ReportEvent | null {
  const line = (field: string): string =>
    block
      .split('\n')
      .find((l) => l.startsWith(`${field}: `))
      ?.slice(field.length + 2) ?? ''
  try {
    const data: unknown = JSON.parse(line('data'))
    const read = Object.hasOwn(READERS, line('event')) ? READERS[line('event')] : null
    return read && typeof data === 'object' && data !== null ? read(data as Data) : null
  } catch {
    return null
  }
}

export interface DesignReportInput extends ArtifactTransport {
  readonly projectId: string
  /** The chat that keeps the card; null when this person cannot write to one. */
  readonly conversationId: string | null
  /** One of the paths a `designs` event listed. */
  readonly projectPath?: string
  readonly onEvent: (event: ReportEvent) => void
}

async function requestReport(input: DesignReportInput): Promise<ReadableStream<BufferSource>> {
  const token = await (input.getToken ?? defaultToken)()
  const path = `/projects/${encodeURIComponent(input.projectId)}/design-reports`
  const res = await (input.fetchImpl ?? globalThis.fetch)(
    joinUrl(input.baseUrl ?? DEFAULT_BASE_URL, path),
    {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'text/event-stream',
        ...(token ? { Authorization: `Bearer ${token}` } : {})
      },
      body: JSON.stringify({
        ...(input.conversationId ? { conversation_id: input.conversationId } : {}),
        ...(input.projectPath ? { project_path: input.projectPath } : {})
      }),
      signal: input.signal
    }
  )
  if (!res.ok || res.body === null) throw await streamFailure(res)
  return res.body
}

/** Makes a report. Resolves when the stream ends; aborting `signal` cancels the work. */
export async function streamDesignReport(input: DesignReportInput): Promise<void> {
  const body = await requestReport(input)
  const reader = body.pipeThrough(new TextDecoderStream()).getReader()
  let buffer = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) return
    const blocks = (buffer + value.replaceAll('\r', '')).split('\n\n')
    buffer = blocks.pop() ?? ''
    for (const block of blocks) {
      const event = parseReportFrame(block)
      if (event) input.onEvent(event)
    }
  }
}
