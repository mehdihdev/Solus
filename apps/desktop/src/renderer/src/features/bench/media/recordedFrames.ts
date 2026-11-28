/**
 * A recorded camera's access units (SOLUSDEV-330 P5, spec 1.15; bench-runs.md, the frames route):
 * `GET …/bench/runs/{run}/sensors/{artifact}/frames?from_ms=&to_ms=` answers a small binary body
 * of its own (`SVU1`). Read like `sessions/runFiles.ts:fetchRunFile` (the bearer, the abort signal
 * from the transport, an error body unwrapped into the envelope's error). `fromMs`/`toMs` count
 * from `summary.started_at`, the route's own origin, never plus `originLeadMs`. The body is
 * untrusted: one that is malformed or past its bounds is refused whole. P6 (spec 1.15): the first
 * reserved byte is the codec, `0` H.264, `1` JPEG, `2` PNG (a converted recording's pictures, one
 * picture a unit); any other value, or a non-zero second or third reserved byte, refuses the body.
 */
import { apiBaseUrl, apiToken, joinUrl, unwrapEnvelope } from '../../../lib/api/client'
import type { RunFileTransport } from '../sessions/runFiles'

export type RecordedCodec = 'h264' | 'jpeg' | 'png'

/** One H.264 access unit (Annex B), or one picture, and its capture time, µs since the epoch. */
export interface RecordedUnit {
  key: boolean
  captureUs: number
  data: Uint8Array
  /** The body's codec; absent reads as H.264 (a unit made by hand). */
  codec?: RecordedCodec
}

export interface RecordedFrameBody {
  truncated: boolean
  codec: RecordedCodec
  units: RecordedUnit[]
}

/** What a read asks, in ms from `summary.started_at`: `toMs` absent, the key at or before. */
export interface RecordedFramesAsk {
  fromMs: number
  toMs?: number
}

const RF_MAGIC = [0x53, 0x56, 0x55, 0x31]
const RF_HEADER_BYTES = 8
/** A unit's length word, its flags byte and its capture time. */
const RF_LENGTH_BYTES = 4
const RF_UNIT_HEAD_BYTES = 9
const RF_FLAG_TRUNCATED = 0x01
const RF_FLAG_KEY = 0x01
const RF_MAX_UNITS = 4096
const RF_MAX_BYTES = 4 * 1024 * 1024 + RF_HEADER_BYTES
/** The codec byte's values (spec 1.15); any other refuses the body. */
const RF_CODECS: readonly RecordedCodec[] = ['h264', 'jpeg', 'png']
const RF_CODEC_AT = 5

const rfMs = (ms: number): string => String(Math.max(0, Math.round(ms)))

/** Which binary read of a sensor segment: a camera's frames or (P6) a lidar's scans. */
export type SensorBodyRoute = 'frames' | 'scans'

function rfPath(
  projectId: string,
  runId: string,
  artifactId: string,
  route: SensorBodyRoute,
  ask: RecordedFramesAsk
): string {
  const base =
    `/projects/${encodeURIComponent(projectId)}/bench/runs/${encodeURIComponent(runId)}` +
    `/sensors/${encodeURIComponent(artifactId)}/${route}`
  const query = new URLSearchParams({ from_ms: rfMs(ask.fromMs) })
  if (ask.toMs !== undefined) query.set('to_ms', rfMs(ask.toMs))
  return `${base}?${query.toString()}`
}

async function rfErrorBody(res: Response): Promise<unknown> {
  try {
    return JSON.parse(await res.text())
  } catch {
    return null
  }
}

/** The binary body of one sensor segment's read, as this person may see it. */
export async function fetchSensorBody(
  target: { projectId: string; runId: string; artifactId: string; route: SensorBodyRoute },
  ask: RecordedFramesAsk,
  transport: RunFileTransport = {}
): Promise<ArrayBuffer> {
  const { projectId, runId, artifactId, route } = target
  const token = await (transport.getToken ?? apiToken)()
  const headers: Record<string, string> = {}
  if (token) headers.Authorization = `Bearer ${token}`
  const res = await (transport.fetchImpl ?? globalThis.fetch)(
    joinUrl(transport.baseUrl ?? apiBaseUrl, rfPath(projectId, runId, artifactId, route, ask)),
    { headers, signal: transport.signal }
  )
  if (res.ok) return res.arrayBuffer()
  return unwrapEnvelope<ArrayBuffer>(res.status, await rfErrorBody(res))
}

/** The frames body of one camera segment of a run, as this person may see it. */
export function fetchRecordedFrames(
  projectId: string,
  runId: string,
  artifactId: string,
  ask: RecordedFramesAsk,
  transport: RunFileTransport = {}
): Promise<ArrayBuffer> {
  return fetchSensorBody({ projectId, runId, artifactId, route: 'frames' }, ask, transport)
}

function rfHeader(bytes: Uint8Array): { truncated: boolean; codec: RecordedCodec } {
  if (bytes.length < RF_HEADER_BYTES) throw new Error('frames body: too short')
  if (bytes.length > RF_MAX_BYTES) throw new Error('frames body: too large')
  if (RF_MAGIC.some((b, i) => bytes[i] !== b)) throw new Error('frames body: wrong magic')
  const codec = RF_CODECS[bytes[RF_CODEC_AT]]
  if (codec === undefined) throw new Error('frames body: unknown codec')
  if (bytes[6] !== 0 || bytes[7] !== 0) throw new Error('frames body: reserved bytes set')
  return { truncated: (bytes[4] & RF_FLAG_TRUNCATED) !== 0, codec }
}

/** The unit at `at` and where the next one starts. */
function rfUnit(view: DataView, bytes: Uint8Array, at: number): [RecordedUnit, number] {
  if (at + RF_LENGTH_BYTES > bytes.length) throw new Error('frames body: cut length')
  const length = view.getUint32(at)
  const start = at + RF_LENGTH_BYTES
  if (length < RF_UNIT_HEAD_BYTES || start + length > bytes.length)
    throw new Error('frames body: length past the body')
  const captureUs = view.getBigInt64(start + 1)
  if (captureUs < 0n || captureUs > BigInt(Number.MAX_SAFE_INTEGER))
    throw new Error('frames body: capture time out of range')
  const unit = {
    key: (bytes[start] & RF_FLAG_KEY) !== 0,
    captureUs: Number(captureUs),
    data: bytes.slice(start + RF_UNIT_HEAD_BYTES, start + length)
  }
  return [unit, start + length]
}

/** The units of a frames body, in order; anything malformed or past its bounds throws. */
export function decodeFrameBody(body: ArrayBuffer): RecordedFrameBody {
  const bytes = new Uint8Array(body)
  const { truncated, codec } = rfHeader(bytes)
  const view = new DataView(body)
  const units: RecordedUnit[] = []
  let at = RF_HEADER_BYTES
  while (at < bytes.length) {
    if (units.length >= RF_MAX_UNITS) throw new Error('frames body: too many units')
    const [unit, next] = rfUnit(view, bytes, at)
    units.push({ ...unit, codec })
    at = next
  }
  return { truncated, codec, units }
}
