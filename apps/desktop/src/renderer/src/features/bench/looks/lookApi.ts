/**
 * A look finding's note and stills (SOLUSDEV-330 P7, spec 1.11 and 1.17; bench-sessions.md §16.7;
 * live-bench.md §10 "A look's finding"). The note is read through the typed client and decoded
 * strictly (an unknown key, more than 3 stills or a word past its bound refuses it); a `404` (the
 * finding is unknown or its camera is hidden from this person) reads null. A still is JPEG bytes
 * behind the bearer, fetched as `runs/runFiles.ts:fetchRunFile` fetches a run's file; a refusal is
 * the envelope's error. The note's `sees` and `what` are a model's words: React text only.
 */
import { api, apiBaseUrl, apiToken, joinUrl, unwrapEnvelope } from '../../../lib/api/client'
import type { ApiClient } from '../../../lib/api/client'
import { ApiError } from '../../../lib/api/envelope.types'
import type { Finding } from '../../../lib/api/findings'
import { benchWire } from '../data/benchPartViewsApi'

/** The rule of a look's finding (findings.md §5). */
export const SOL_LOOK_RULE = 'sol_look'
/** A look finding's evidence keys that are ids, left out of the card's generic list. */
const LOOK_EVIDENCE_IDS: ReadonlySet<string> = new Set([
  'look_id',
  'camera_id',
  'still_ids',
  'note_id'
])

/** The evidence the card lists: a look finding's without its ids (its strip shows the look). */
export function withoutLookIds(
  finding: Pick<Finding, 'rule_id' | 'evidence'>
): Record<string, unknown> {
  if (finding.rule_id !== SOL_LOOK_RULE) return finding.evidence
  return Object.fromEntries(
    Object.entries(finding.evidence).filter(([key]) => !LOOK_EVIDENCE_IDS.has(key))
  )
}

export interface LookStillView {
  artifactId: string
  at: string
  width: number
  height: number
}

export interface LookNoteView {
  findingId: string
  lookId: string
  cameraId: string
  trigger: string
  at: string
  sees: string
  what: string | null
  stills: LookStillView[]
}

export interface LookStillTransport {
  fetch?: typeof fetch
  getToken?: () => Promise<string | null>
  baseUrl?: string
}

/** = the server's `LOOK_STILLS_MAX`, `LOOK_STILL_MAX_WIDTH/HEIGHT`, `LOOK_SEES/WHAT_MAX_CHARS`. */
const STILLS_MAX = 3
const STILL_MAX_WIDTH = 640
const STILL_MAX_HEIGHT = 360
const SEES_MAX = 400
const WHAT_MAX = 200
/** = the server's `LookTrigger`. */
const TRIGGERS = ['finding', 'change', 'cadence', 'asked', 'watch'] as const
const NOT_FOUND = 404

const { array, count, instant, nullable, oneOf, shape, text, uuid } = benchWire

const between =
  (max: number) =>
  (value: unknown): boolean =>
    count(value) && (value as number) >= 1 && (value as number) <= max

const stillShape = shape({
  artifact_id: uuid,
  at: instant,
  width: between(STILL_MAX_WIDTH),
  height: between(STILL_MAX_HEIGHT)
})

/** Every key of the server's `LookNoteOut`; `what` defaults to None, so absent reads null. */
const noteShape = shape({
  finding_id: uuid,
  look_id: uuid,
  camera_id: uuid,
  trigger: oneOf(...TRIGGERS),
  at: instant,
  sees: text(SEES_MAX, 0),
  what: (value) => value === undefined || nullable(text(WHAT_MAX, 0))(value),
  stills: array(STILLS_MAX, stillShape)
})

function lookStillView(raw: Record<string, unknown>): LookStillView {
  return {
    artifactId: raw.artifact_id as string,
    at: raw.at as string,
    width: raw.width as number,
    height: raw.height as number
  }
}

/** The note as the route answers it; a value that does not decode throws. */
export function decodeLookNote(raw: unknown): LookNoteView {
  if (!benchWire.isRecord(raw) || !noteShape(raw)) throw new Error('Invalid look note.')
  return {
    findingId: raw.finding_id as string,
    lookId: raw.look_id as string,
    cameraId: raw.camera_id as string,
    trigger: raw.trigger as string,
    at: raw.at as string,
    sees: raw.sees as string,
    what: (raw.what ?? null) as string | null,
    stills: (raw.stills as Record<string, unknown>[]).map(lookStillView)
  }
}

const lookPath = (projectId: string, findingId: string): string =>
  `/projects/${encodeURIComponent(projectId)}/bench/looks/${encodeURIComponent(findingId)}`

/** What a look saw, or null on `404` (unknown, or its camera hidden from this person). */
export async function getLookNote(
  projectId: string,
  findingId: string,
  client: ApiClient = api
): Promise<LookNoteView | null> {
  try {
    return decodeLookNote(await client.request<unknown>(lookPath(projectId, findingId)))
  } catch (error) {
    if (error instanceof ApiError && error.status === NOT_FOUND) return null
    throw error
  }
}

async function lookErrorBody(res: Response): Promise<unknown> {
  try {
    return JSON.parse(await res.text())
  } catch {
    return null
  }
}

/** One still a look kept, as JPEG bytes; a refusal rejects with the envelope's error. */
export async function fetchLookStill(
  projectId: string,
  findingId: string,
  artifactId: string,
  transport: LookStillTransport = {}
): Promise<ArrayBuffer> {
  const token = await (transport.getToken ?? apiToken)()
  const headers: Record<string, string> = {}
  if (token) headers.Authorization = `Bearer ${token}`
  const path = `${lookPath(projectId, findingId)}/stills/${encodeURIComponent(artifactId)}`
  const res = await (transport.fetch ?? globalThis.fetch)(
    joinUrl(transport.baseUrl ?? apiBaseUrl, path),
    { headers }
  )
  if (res.ok) return res.arrayBuffer()
  return unwrapEnvelope<ArrayBuffer>(res.status, await lookErrorBody(res))
}
