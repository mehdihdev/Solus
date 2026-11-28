/**
 * A recording opened from a file (SOLUSDEV-330 P6; spec 1.5, 1.15, 1.19): the upload (an XHR, for
 * its progress, built like `sessions/runFiles.ts:fetchRunFile`), the job read and a converted
 * run's topics (the typed client). Both decoders are strict: an unknown key or word refuses the
 * answer. Every name in a bag is untrusted: bounded here, shown as React text only.
 */
import { api, apiBaseUrl, apiToken, joinUrl, unwrapEnvelope } from '../../../lib/api/client'
import type { ApiClient } from '../../../lib/api/client'
import { ApiError } from '../../../lib/api/envelope.types'
import { withinCodePoints } from '../data/benchText'

export type BagFormat = 'mcap' | 'ros2_db3'
export type ImportState = 'queued' | 'converting' | 'filing' | 'judging' | 'done' | 'failed'
export type ImportReason =
  | 'not_a_recording'
  | 'too_large'
  | 'short_body'
  | 'unreadable'
  | 'unsupported'
  | 'limit_exceeded'
  | 'timed_out'
  | 'converter_failed'
  | 'project_cap'
  | 'interrupted'
  | 'filing_failed'

/** `ImportJobOut` (spec 1.5). `reason` is set exactly when `state` is `failed`. */
export interface ImportJob {
  importId: string
  state: ImportState
  name: string
  format: BagFormat
  bytes: number
  /** Set from `filing` on: the run exists from then. */
  runId: string | null
  reason: ImportReason | null
  /** Which bound of the spec's 1.2 was passed; only with `limit_exceeded`. */
  limit: string | null
  createdAt: string
  updatedAt: string
}

/** One device of a converted run (`RecordingChannel`, spec 1.4). */
export interface RecordingChannel {
  deviceId: string
  topic: string
  type: string
  kind: 'scalar' | 'camera' | 'lidar' | 'raw'
  count: number
  rateHz: number | null
  firstAt: string | null
  lastAt: string | null
  signals: string[]
  /** Why a channel stayed raw; set exactly when `kind` is `raw`. */
  reason: string | null
  partId: string | null
}

/** `RecordingTopicsOut` (spec 1.15): what this viewer may see of a converted run's file. */
export interface RecordingTopics {
  fileName: string
  format: BagFormat
  durationMs: number
  rebased: boolean
  /** In the stored order (by device id). */
  channels: RecordingChannel[]
  channelsCut: number
  namesRefused: number
  messagesLate: number
  stop: string | null
  judged: 'pending' | 'done' | 'failed'
  unchecked: number
  robotHintName: string | null
  robotHintOverlap: number
  /** Device id to at most 3 visible part names, unmapped channels only. */
  candidates: Record<string, string[]>
}

export interface RecordingUploadTransport {
  createXhr?: () => XMLHttpRequest
  getToken?: () => Promise<string | null>
  baseUrl?: string
  signal?: AbortSignal
}

/** Why the client refuses a file before sending it (`BENCH_COPY.recording.refused`). */
export type RecordingFileRefusal = 'empty' | 'tooLarge' | 'notABag'

/** A file refused before any request; `reason` names its copy line. */
export class RecordingFileRefused extends Error {
  readonly reason: RecordingFileRefusal
  constructor(reason: RecordingFileRefusal) {
    super(`The file was refused before it was sent (${reason}).`)
    this.name = 'RecordingFileRefused'
    this.reason = reason
  }
}

export const RECORDING_ACCEPT = '.mcap,.db3'
export const RECORDING_MAX_BYTES = 512 * 1024 * 1024

const EXTENSION = /\.(?:mcap|db3)$/i
/** The server's words (spec 1.3), each list space-separated. */
const FORMATS = 'mcap ros2_db3'
const STATES = 'queued converting filing judging done failed'
const REASONS =
  'not_a_recording too_large short_body unreadable unsupported limit_exceeded timed_out converter_failed project_cap interrupted filing_failed'
const LIMITS =
  'chunk_size chunks channels schemas schema_text message_size metadata types fields depth array string image file_size cpu'
const KINDS = 'scalar camera lidar raw'
const RAW_REASONS =
  'no_definition undecodable not_numeric too_many_signals no_key_unit name_refused empty'
const STOPS = 'session_cap segment_limit message_limit duration_limit'
const JUDGED = 'pending done failed'
/** The server's bounds (spec 1.2). */
const MAX_CHANNELS = 256
const MAX_SIGNALS = 256
const MAX_CANDIDATES = 3
const MAX_RECORDING_MS = 6 * 3600 * 1000
const CHANNEL_NAME = /^\/?[A-Za-z0-9_][A-Za-z0-9_./:@+-]*$/
const SIGNAL_NAME = /^[A-Za-z_][A-Za-z0-9_.[\]-]*$/
const UUID = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i
const TIMESTAMP = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/

type Check = (value: unknown) => boolean
type Fields = Record<string, unknown>

const isFields = (value: unknown): value is Fields =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
const word = (words: string): Check => {
  const list: readonly unknown[] = words.split(' ')
  return (value) => list.includes(value)
}
/** A nullable field: null, or left out, or passing `check`. */
const orNull =
  (check: Check): Check =>
  (value) =>
    value === null || value === undefined || check(value)
const count =
  (max = Number.MAX_SAFE_INTEGER): Check =>
  (value) =>
    Number.isSafeInteger(value) && (value as number) >= 0 && (value as number) <= max
const named =
  (max: number, pattern?: RegExp): Check =>
  (value) =>
    withinCodePoints(value, max) && (pattern === undefined || pattern.test(value))
const uuid: Check = (value) => typeof value === 'string' && UUID.test(value)
const timestamp: Check = (value) =>
  typeof value === 'string' && TIMESTAMP.test(value) && Number.isFinite(Date.parse(value))
const flag: Check = (value) => typeof value === 'boolean'
const rate: Check = (value) =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1_000_000
const listOf =
  (max: number, check: Check): Check =>
  (value) =>
    Array.isArray(value) && value.length <= max && value.every(check)
/** Exactly these keys (a nullable one may be left out), each passing its check. */
const exactly =
  (fields: Record<string, Check>): Check =>
  (value) =>
    isFields(value) &&
    Object.keys(value).every((key) => Object.hasOwn(fields, key)) &&
    Object.entries(fields).every(([key, check]) => check(value[key]))

const jobShape = exactly({
  import_id: uuid,
  state: word(STATES),
  name: named(255),
  format: word(FORMATS),
  bytes: count(RECORDING_MAX_BYTES),
  run_id: orNull(uuid),
  reason: orNull(word(REASONS)),
  limit: orNull(word(LIMITS)),
  created_at: timestamp,
  updated_at: timestamp
})
const channelShape = exactly({
  device_id: named(512, CHANNEL_NAME),
  topic: named(256, CHANNEL_NAME),
  type: named(128, CHANNEL_NAME),
  kind: word(KINDS),
  count: count(),
  rate_hz: orNull(rate),
  first_at: orNull(timestamp),
  last_at: orNull(timestamp),
  signals: listOf(MAX_SIGNALS, named(128, SIGNAL_NAME)),
  reason: orNull(word(RAW_REASONS)),
  part_id: orNull(uuid)
})
const topicsShape = exactly({
  file_name: named(255),
  format: word(FORMATS),
  duration_ms: count(MAX_RECORDING_MS),
  rebased: flag,
  channels: listOf(MAX_CHANNELS, channelShape),
  channels_cut: count(),
  names_refused: count(),
  messages_late: count(),
  stop: orNull(word(STOPS)),
  judged: word(JUDGED),
  unchecked: count(),
  robot_hint_name: orNull(named(120)),
  robot_hint_overlap: count(),
  candidates: (value) =>
    isFields(value) &&
    Object.keys(value).length <= MAX_CHANNELS &&
    Object.entries(value).every(
      ([key, names]) => named(512, CHANNEL_NAME)(key) && listOf(MAX_CANDIDATES, named(512))(names)
    )
})

const present = (value: unknown): boolean => value !== null && value !== undefined

/** The job's own rules: a reason exactly when failed, a limit only with `limit_exceeded`. */
const jobHolds = (raw: Fields): boolean =>
  present(raw.reason) === (raw.state === 'failed') &&
  (!present(raw.limit) || raw.reason === 'limit_exceeded')

/** A raw channel states why; every device is listed once. */
const channelsHold = (channels: Fields[]): boolean =>
  channels.every((channel) => present(channel.reason) === (channel.kind === 'raw')) &&
  new Set(channels.map((channel) => channel.device_id)).size === channels.length

function refused(): never {
  throw new Error('Invalid recording response; it could not be read safely.')
}

const nullable = <T>(value: unknown): T | null => (present(value) ? (value as T) : null)

/** `ImportJobOut` as the desktop keeps it; anything off the spec's shape throws. */
export function decodeImportJob(raw: unknown): ImportJob {
  if (!jobShape(raw) || !isFields(raw) || !jobHolds(raw)) return refused()
  return {
    importId: raw.import_id as string,
    state: raw.state as ImportState,
    name: raw.name as string,
    format: raw.format as BagFormat,
    bytes: raw.bytes as number,
    runId: nullable(raw.run_id),
    reason: nullable(raw.reason),
    limit: nullable(raw.limit),
    createdAt: raw.created_at as string,
    updatedAt: raw.updated_at as string
  }
}

function channelOf(raw: Fields): RecordingChannel {
  return {
    deviceId: raw.device_id as string,
    topic: raw.topic as string,
    type: raw.type as string,
    kind: raw.kind as RecordingChannel['kind'],
    count: raw.count as number,
    rateHz: nullable(raw.rate_hz),
    firstAt: nullable(raw.first_at),
    lastAt: nullable(raw.last_at),
    signals: [...(raw.signals as string[])],
    reason: nullable(raw.reason),
    partId: nullable(raw.part_id)
  }
}

/** `RecordingTopicsOut` as the desktop keeps it: at most 256 channels, 3 names a candidate. */
export function decodeRecordingTopics(raw: unknown): RecordingTopics {
  if (!topicsShape(raw) || !isFields(raw)) return refused()
  const channels = raw.channels as Fields[]
  if (!channelsHold(channels)) return refused()
  return {
    fileName: raw.file_name as string,
    format: raw.format as BagFormat,
    durationMs: raw.duration_ms as number,
    rebased: raw.rebased as boolean,
    channels: channels.map(channelOf),
    channelsCut: raw.channels_cut as number,
    namesRefused: raw.names_refused as number,
    messagesLate: raw.messages_late as number,
    stop: nullable(raw.stop),
    judged: raw.judged as RecordingTopics['judged'],
    unchecked: raw.unchecked as number,
    robotHintName: nullable(raw.robot_hint_name),
    robotHintOverlap: raw.robot_hint_overlap as number,
    candidates: structuredClone(raw.candidates as Record<string, string[]>)
  }
}

const projectPath = (projectId: string): string =>
  `/projects/${encodeURIComponent(projectId)}/bench`

/** One conversion job, for its uploader in its project (404 for anyone else). */
export async function getImportJob(
  projectId: string,
  importId: string,
  client: ApiClient = api
): Promise<ImportJob> {
  const path = `${projectPath(projectId)}/recordings/${encodeURIComponent(importId)}`
  return decodeImportJob(await client.request<unknown>(path))
}

/** A converted run's topics as this viewer may see them (404: not a converted recording). */
export async function getRecordingTopics(
  projectId: string,
  runId: string,
  client: ApiClient = api
): Promise<RecordingTopics> {
  const path = `${projectPath(projectId)}/runs/${encodeURIComponent(runId)}/topics`
  return decodeRecordingTopics(await client.request<unknown>(path))
}

/** Why the client refuses a file before sending it, or null: the server decides the rest. */
export function recordingFileRefusal(
  file: Pick<File, 'name' | 'size'>
): RecordingFileRefusal | null {
  if (file.size <= 0) return 'empty'
  if (file.size > RECORDING_MAX_BYTES) return 'tooLarge'
  return EXTENSION.test(file.name) ? null : 'notABag'
}

const abortError = (): DOMException => new DOMException('The upload was cancelled.', 'AbortError')

function parseBody(text: string): unknown {
  if (!text) return null
  try {
    return JSON.parse(text)
  } catch {
    return null
  }
}

/** The answer of a finished upload: the accepted job, or the envelope's error thrown. */
const answeredJob = (xhr: XMLHttpRequest): ImportJob =>
  decodeImportJob(unwrapEnvelope<unknown>(xhr.status, parseBody(xhr.responseText)))

function sendUpload(
  xhr: XMLHttpRequest,
  file: File,
  onProgress: (sent: number, total: number) => void,
  signal: AbortSignal | undefined
): Promise<ImportJob> {
  return new Promise<ImportJob>((resolve, reject) => {
    const onAbort = (): void => xhr.abort()
    const settle = (finish: () => void): void => {
      signal?.removeEventListener('abort', onAbort)
      finish()
    }
    xhr.upload.onprogress = (event) =>
      onProgress(event.loaded, event.lengthComputable ? event.total : file.size)
    xhr.onload = () =>
      settle(() => void Promise.resolve(xhr).then(answeredJob).then(resolve, reject))
    xhr.onerror = () =>
      settle(() => reject(new ApiError(0, 'network_error', 'The upload did not reach Solus.')))
    xhr.onabort = () => settle(() => reject(abortError()))
    signal?.addEventListener('abort', onAbort, { once: true })
    xhr.send(file)
  })
}

/**
 * Streams one file to `POST …/bench/recordings?name=`: the file as the body, octet-stream, the
 * bearer. Resolves with the queued job; a refusal rejects with the envelope's error, an abort
 * with an `AbortError`. Refused before any request: an empty file, one over 512 MiB, a name that
 * does not end `.mcap` or `.db3` (`RecordingFileRefused`).
 */
export async function uploadRecording(
  projectId: string,
  file: File,
  onProgress: (sent: number, total: number) => void,
  transport: RecordingUploadTransport = {}
): Promise<ImportJob> {
  const refusal = recordingFileRefusal(file)
  if (refusal !== null) throw new RecordingFileRefused(refusal)
  const token = await (transport.getToken ?? apiToken)()
  if (transport.signal?.aborted) throw abortError()
  const xhr = (transport.createXhr ?? (() => new XMLHttpRequest()))()
  const path = `${projectPath(projectId)}/recordings?name=${encodeURIComponent(file.name)}`
  xhr.open('POST', joinUrl(transport.baseUrl ?? apiBaseUrl, path))
  xhr.setRequestHeader('Content-Type', 'application/octet-stream')
  xhr.setRequestHeader('Accept', 'application/json')
  if (token) xhr.setRequestHeader('Authorization', `Bearer ${token}`)
  return sendUpload(xhr, file, onProgress, transport.signal)
}
