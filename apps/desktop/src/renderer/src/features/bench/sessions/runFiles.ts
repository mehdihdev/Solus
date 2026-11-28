/**
 * A run's two downloads (spec 1.14, V8; bench-runs.md "A run's files"): the per-viewer full-rate
 * recording (`GET …/bench/runs/{id}/recording`, MCAP) and the per-viewer session file
 * (`GET …/bench/runs/{id}/manifest`). Both need the bearer, so they are fetched here, like
 * `sol/solApi.ts:fetchArtifactBlob`, and handed back as bytes; a refusal is the envelope's error.
 * No size cap beyond the server's.
 */
import { apiBaseUrl, apiToken, joinUrl, unwrapEnvelope } from '../../../lib/api/client'

export type RunFileKind = 'recording' | 'manifest'

export interface RunFileTransport {
  signal?: AbortSignal
  fetchImpl?: typeof fetch
  getToken?: () => Promise<string | null>
  baseUrl?: string
}

const EXTENSION: Record<RunFileKind, string> = {
  recording: '.mcap',
  manifest: '.bench-run.json'
}
const NAME_LIMIT = 80
const UNSAFE = /[^A-Za-z0-9 ._-]/g

/** The run's name as the server names its attachment: unsafe characters `_`, cut to 80, else `run`. */
export function runFileName(name: string, file: RunFileKind): string {
  const safe = name.replace(UNSAFE, '_').slice(0, NAME_LIMIT)
  return `${safe || 'run'}${EXTENSION[file]}`
}

async function errorBody(res: Response): Promise<unknown> {
  try {
    return JSON.parse(await res.text())
  } catch {
    return null
  }
}

/** The bytes of one of a run's files, as this person may see them. */
export async function fetchRunFile(
  projectId: string,
  runId: string,
  file: RunFileKind,
  transport: RunFileTransport = {}
): Promise<Blob> {
  const token = await (transport.getToken ?? apiToken)()
  const headers: Record<string, string> = {}
  if (token) headers.Authorization = `Bearer ${token}`
  const path = `/projects/${encodeURIComponent(projectId)}/bench/runs/${encodeURIComponent(runId)}/${file}`
  const res = await (transport.fetchImpl ?? globalThis.fetch)(
    joinUrl(transport.baseUrl ?? apiBaseUrl, path),
    { headers, signal: transport.signal }
  )
  if (res.ok) return res.blob()
  return unwrapEnvelope<Blob>(res.status, await errorBody(res))
}

/** Saves bytes under a file name through an anchor, as the run evidence did. */
export function saveRunFile(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = name
  anchor.click()
  URL.revokeObjectURL(url)
}
