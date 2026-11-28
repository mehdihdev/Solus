import type {
  BenchChannelDisplay,
  BenchDeviceRecent,
  BenchSignalSeries
} from '../../lib/api/resources'
import { withinCodePoints } from './data/benchText'

const DISPLAYS: readonly BenchChannelDisplay[] = [
  'plot',
  'angle',
  'orientation',
  'video',
  'scan',
  'points',
  'state',
  'text'
]

export function benchSocketUrl(base: string, session: string): string {
  const url = new URL(base)
  if (!['http:', 'https:'].includes(url.protocol)) throw new Error('Unsupported API URL')
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  url.pathname = `${url.pathname.replace(/\/+$/, '').replace(/\/api\/v1$/, '')}/ws/v1/bench/sessions/${encodeURIComponent(session)}`
  url.search = ''
  url.hash = ''
  return url.toString()
}
function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value))
    throw new Error('Invalid telemetry')
  return value as Record<string, unknown>
}
/** A string of 1 to `max` code points, as the server counts. */
function text(value: unknown, max: number): string {
  if (!withinCodePoints(value, max)) throw new Error('Invalid telemetry text')
  return value
}
function list(value: unknown, max: number): unknown[] {
  if (!Array.isArray(value) || value.length > max) throw new Error('Invalid telemetry list')
  return value
}
function finite(value: unknown): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) throw new Error('Invalid range')
  return value
}
/** A channel's declared display and display range (SOLUSDEV-326). An unknown display
 * decodes as absent (a plot); the range is checked like the rest. */
function presentation(row: Record<string, unknown>): Pick<BenchSignalSeries, 'display' | 'range'> {
  const display = DISPLAYS.find((known) => known === row.display)
  const shown = display ? { display } : {}
  if (row.range === undefined) return shown
  const range = record(row.range)
  const [min, max] = [finite(range.min), finite(range.max)]
  if (min >= max) throw new Error('Invalid range')
  return { ...shown, range: { min, max } }
}
/** A declared channel role; an unknown one decodes as `null` (no role). */
function knownRole(role: unknown): BenchSignalSeries['display_role'] {
  if (role === undefined || role === 'primary' || role === 'diagnostic') return role
  return null
}
function series(value: unknown): BenchSignalSeries {
  const row = record(value)
  const role = knownRole(row.display_role)
  return {
    signal: text(row.signal, 128),
    display_role: role,
    ...presentation(row),
    points: list(row.points, 128).map((item) => {
      const point = record(item)
      const timestamp = text(point.timestamp, 64)
      if (
        !Number.isFinite(Date.parse(timestamp)) ||
        typeof point.value !== 'number' ||
        !Number.isFinite(point.value)
      )
        throw new Error('Invalid sample')
      return {
        timestamp,
        value: point.value,
        unit: point.unit == null ? null : text(point.unit, 64)
      }
    })
  }
}
export function decodeBenchFrame(
  raw: unknown,
  project: string,
  session: string
): BenchDeviceRecent[] {
  if (typeof raw !== 'string' || raw.length > 4_194_304) throw new Error('Oversized telemetry')
  const frame = record(JSON.parse(raw))
  if (frame.type !== 'telemetry' || frame.project_id !== project || frame.session_id !== session)
    throw new Error('Wrong telemetry scope')
  const devices = list(frame.devices, 64).map((item) => {
    const row = record(item)
    const signals = list(row.signals, 256).map(series)
    if (new Set(signals.map((s) => s.signal)).size !== signals.length)
      throw new Error('Duplicate channel')
    return {
      device_id: text(row.device_id, 512),
      resolved_entity_id: row.resolved_entity_id === null ? null : text(row.resolved_entity_id, 64),
      signals
    }
  })
  if (new Set(devices.map((d) => d.device_id)).size !== devices.length)
    throw new Error('Duplicate device')
  return devices
}

export type BenchFrameKind = 'telemetry' | 'heartbeat' | 'other'

/** Classifies one stream frame. Oversized, non-JSON or non-object frames throw; a
 * telemetry or heartbeat frame for another project or session throws; any other
 * `type` (or none) is `'other'`, which clients ignore. */
export function benchFrameKind(raw: unknown, project: string, session: string): BenchFrameKind {
  if (typeof raw !== 'string' || raw.length > 4_194_304) throw new Error('Invalid frame')
  const frame = record(JSON.parse(raw))
  if (frame.type !== 'telemetry' && frame.type !== 'heartbeat') return 'other'
  if (frame.project_id !== project || frame.session_id !== session)
    throw new Error('Wrong frame scope')
  return frame.type
}

export function isBenchHeartbeat(raw: unknown, project: string, session: string): boolean {
  return benchFrameKind(raw, project, session) === 'heartbeat'
}

/** Close codes after which the socket never comes back: a refused frame (1008) and the
 * server's scope and auth refusals. A normal close (1000) may reconnect. */
const FINAL_CLOSE_CODES: readonly number[] = [1008, 4400, 4401, 4403, 4404]
/** Reconnects after this many failures in a row stop; a valid frame starts the count again. */
const MAX_FAILURES_IN_A_ROW = 5

/** A single authenticated read-only connection. Reconnect is bounded to five failures in a
 * row; REST is available immediately on loss. No motion/control frames or URL credentials. */
export function connectBenchStream(options: {
  baseUrl: string
  project: string
  session: string
  token: string
  receive: (devices: BenchDeviceRecent[]) => void
  unavailable: (blocked?: boolean) => void
}): () => void {
  let disposed = false
  let socket: WebSocket | null = null
  let retry: ReturnType<typeof setTimeout> | undefined
  let deadline: ReturnType<typeof setTimeout> | undefined
  let attempts = 0
  const open = (): void => {
    if (disposed) return
    const current = new WebSocket(benchSocketUrl(options.baseUrl, options.session))
    socket = current
    const active = (): boolean => !disposed && socket === current
    const watch = (): void => {
      clearTimeout(deadline)
      deadline = setTimeout(() => {
        if (active()) {
          options.unavailable()
          current.close()
        }
      }, 10_000)
    }
    watch()
    current.onopen = () => {
      if (active())
        current.send(
          JSON.stringify({
            type: 'authenticate',
            token: options.token,
            project_id: options.project
          })
        )
    }
    current.onmessage = (event) => {
      if (!active()) return
      try {
        const kind = benchFrameKind(event.data, options.project, options.session)
        if (kind === 'telemetry')
          options.receive(decodeBenchFrame(event.data, options.project, options.session))
        if (kind !== 'other') attempts = 0
        watch()
      } catch {
        options.unavailable()
        current.close(1008, 'Invalid telemetry frame')
      }
    }
    current.onerror = () => {
      if (active()) {
        options.unavailable()
        current.close()
      }
    }
    current.onclose = (event) => {
      if (!active()) return
      clearTimeout(deadline)
      options.unavailable([4401, 4403, 4404].includes(event.code))
      if (FINAL_CLOSE_CODES.includes(event.code) || attempts >= MAX_FAILURES_IN_A_ROW) return
      retry = setTimeout(open, Math.min(1000 * 2 ** attempts++, 16_000))
    }
  }
  open()
  return () => {
    disposed = true
    clearTimeout(retry)
    clearTimeout(deadline)
    socket?.close()
  }
}
