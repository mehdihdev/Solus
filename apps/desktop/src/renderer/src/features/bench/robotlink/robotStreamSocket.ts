/**
 * One robot computer stream's socket (SOLUSDEV-330 P10, spec 1.13 R5, 1.19): it sends the media
 * socket's `authenticate` frame first and nothing after, then reads binary frames only: video as
 * `media_units.pack_unit` (version 1, flags bit 0 key, capture µs i64be, the unit), scans as
 * `kind u8 ‖ body` in P6's stored layouts (1 polar: angle_min, angle_increment f32le, count u32le,
 * ranges f32le; 2 points: count u32le, xyz f32le). Every byte is untrusted: a frame past its bound
 * or whose count is not its length is dropped and counted; a text frame is ignored and counted.
 * It reconnects at most once a second (five losses with no good frame, or a final code, end it)
 * and holds at most 4 sockets a session view. Socket, token and timers are injected.
 */
import { apiBaseUrl } from '../../../lib/api/client'
import type { BenchSession } from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import type { SessionStream, SessionStreamKind } from '../benchScreen.types'
import { benchSocketUrl } from '../benchStream'
import { decodeSessionStreams } from '../data/benchStreams'
import type { WebSocketLike } from '../media/mediaSender'
import { MAX_SCAN_POINTS, type LidarScan } from '../windows/lidarScan'
import type { LiveUnit } from './liveVideo'

/** Robot stream sockets one session view holds at once. */
export const ROBOT_SOCKETS_PER_VIEW = 4
/** The wait before a lost socket is opened again: at most one reconnect a second. */
export const ROBOT_RECONNECT_MS = 1000
/** The largest frame read, header included (the media socket's unit bound). */
export const LIVE_UNIT_MAX_BYTES = 1024 * 1024

const RS_FAILURES_MAX = 5
/** The bench stream's final codes, and a normal close (the stream or the session ended). */
const RS_FINAL_CODES: readonly number[] = [1000, 1008, 4400, 4401, 4403, 4404]
const RS_EXPIRED_CODE = 4401 // the token expired: final here, the window reopens on a fresh one
const RS_UNIT_HEADER = 10
const RS_HIGH_MAX = 0x1f_ffff // the high word of a capture time that stays a safe integer
const RS_SCAN_KINDS: Readonly<Record<number, LidarScan['kind']>> = { 1: 'scan', 2: 'points' }
const RS_POLAR_HEAD = 12
const RS_POINTS_HEAD = 4
const RS_CAMERA_PROVIDER = 'local_media'

export type RobotStreamPhase = 'connecting' | 'open' | 'reconnecting' | 'closed' | 'failed' | 'full'
export type RobotStreamWant = 'video' | 'lidar'
export type RobotStreamCounts = { text: number; malformed: number }
export type RobotStreamSocket = { counts(): RobotStreamCounts; close(): void }

export interface RobotStreamTarget {
  projectId: string
  sessionId: string
  streamId: string
  kind: SessionStreamKind
}

export interface RobotStreamHandlers {
  unit?: (unit: LiveUnit) => void
  /** A video unit was lost (a bad frame or a lost socket): the video waits for a key. */
  gap?: () => void
  scan?: (scan: LidarScan) => void
  phase?: (phase: RobotStreamPhase) => void
  /** The server closed for an expired token (4401, final for this socket); `fresher`: a token
   *  other than the one sent is held now. */
  expired?: (fresher: boolean) => void
}

export interface RobotStreamDeps {
  open: (url: string) => WebSocketLike
  /** Read at every attempt, so a refreshed token is the next one sent. */
  token: () => string | null
  baseUrl: string
  /** Runs `fn` after `ms`; the answer cancels it. */
  setTimer: (fn: () => void, ms: number) => () => void
  now: () => number
  slots: RobotSocketSlots
}

export interface RobotStreamFound {
  sessionId: string
  stream: SessionStream
}

const RS_KINDS: Readonly<Record<RobotStreamWant, readonly SessionStreamKind[]>> = {
  video: ['video'],
  lidar: ['scan', 'points']
}

/** The part's live stream of a robot session (active, not this computer's cameras), else null. */
export function robotStreamOf(
  sessions: readonly BenchSession[],
  partId: string,
  want: RobotStreamWant
): RobotStreamFound | null {
  const fits = (s: SessionStream): boolean =>
    s.part_id === partId && s.status === 'live' && RS_KINDS[want].includes(s.kind)
  for (const session of sessions) {
    if (session.status !== 'active' || session.provider === RS_CAMERA_PROVIDER) continue
    const stream = rsStreams(session).find(fits)
    if (stream) return { sessionId: session.id, stream }
  }
  return null
}

function rsStreams(session: BenchSession): SessionStream[] {
  try {
    return decodeSessionStreams(session)
  } catch {
    return []
  }
}

/** The robot stream sockets each session view holds, at most `max` a view. */
export class RobotSocketSlots {
  private held: ReadonlyMap<string, number> = new Map()
  constructor(readonly max: number = ROBOT_SOCKETS_PER_VIEW) {}

  count = (view: string): number => this.held.get(view) ?? 0

  take(view: string): boolean {
    const count = this.count(view)
    if (count < this.max) this.held = new Map(this.held).set(view, count + 1)
    return count < this.max
  }

  give(view: string): void {
    const next = new Map(this.held).set(view, this.count(view) - 1)
    if (this.count(view) <= 1) next.delete(view)
    this.held = next
  }
}

/** The app's one ledger of robot stream sockets, per session view. */
export const robotSocketSlots = new RobotSocketSlots()

/** R5's URL: the bench socket's path plus `/streams/{stream}`. */
export function robotStreamUrl(base: string, sessionId: string, streamId: string): string {
  const url = new URL(benchSocketUrl(base, sessionId))
  url.pathname = `${url.pathname}/streams/${encodeURIComponent(streamId)}`
  return url.toString()
}

/** One `pack_unit` frame as a unit (a view of its bytes), else null. */
export function decodeLiveUnit(frame: ArrayBuffer): LiveUnit | null {
  if (frame.byteLength <= RS_UNIT_HEADER || frame.byteLength > LIVE_UNIT_MAX_BYTES) return null
  const view = new DataView(frame)
  const [version, flags, high] = [view.getUint8(0), view.getUint8(1), view.getUint32(2)]
  if (version !== 1 || (flags & ~1) !== 0 || high > RS_HIGH_MAX) return null
  const captureUs = high * 2 ** 32 + view.getUint32(6)
  return { key: flags === 1, captureUs, data: new Uint8Array(frame, RS_UNIT_HEADER) }
}

/** The point count a body states, when the frame's length is exactly that many points. */
function rsCount(view: DataView, head: number, floatsPerPoint: number): number | null {
  if (view.byteLength < 1 + head) return null
  const count = view.getUint32(head - 3, true)
  const fits = count <= MAX_SCAN_POINTS && 1 + head + count * floatsPerPoint * 4 === view.byteLength
  return fits ? count : null
}

const rsFloats = (view: DataView, at: number, count: number): Float32Array =>
  Float32Array.from({ length: count }, (_, i) => view.getFloat32(at + i * 4, true))

function rsPolar(view: DataView, at: number): LidarScan | null {
  const count = rsCount(view, RS_POLAR_HEAD, 1)
  if (count === null) return null
  const [angleMin, step] = [view.getFloat32(1, true), view.getFloat32(5, true)]
  const angles = Float32Array.from({ length: count }, (_, i) => angleMin + i * step)
  return { kind: 'scan', angles, ranges: rsFloats(view, 1 + RS_POLAR_HEAD, count), at }
}

function rsPoints(view: DataView, at: number): LidarScan | null {
  const count = rsCount(view, RS_POINTS_HEAD, 3)
  return count === null ? null : { kind: 'points', xyz: rsFloats(view, 5, count * 3), at }
}

/** One `kind u8 ‖ body` frame as a scan arrived at `atMs`, else null. */
export function decodeRobotScan(frame: ArrayBuffer, atMs: number): LidarScan | null {
  if (frame.byteLength < 1 || frame.byteLength > LIVE_UNIT_MAX_BYTES) return null
  const view = new DataView(frame)
  const kind = RS_SCAN_KINDS[view.getUint8(0)]
  if (kind === undefined) return null
  return kind === 'scan' ? rsPolar(view, atMs) : rsPoints(view, atMs)
}

const rsIsBuffer = (data: unknown): data is ArrayBuffer =>
  Object.prototype.toString.call(data) === '[object ArrayBuffer]'

class RsStream {
  private socket: WebSocketLike | null = null
  private cancelRetry: (() => void) | null = null
  private failures = 0
  private ended = false
  private sent: string | null = null // the token last sent: held here only, never handed out
  private tally: RobotStreamCounts = { text: 0, malformed: 0 }
  private readonly slotted: boolean

  constructor(
    private readonly deps: RobotStreamDeps,
    private readonly target: RobotStreamTarget,
    private readonly handlers: RobotStreamHandlers
  ) {
    this.slotted = deps.slots.take(target.sessionId)
    if (this.slotted) this.connect()
    else this.stop('full')
  }

  counts = (): RobotStreamCounts => ({ ...this.tally })
  close = (): void => this.stop('closed')

  private connect(): void {
    this.cancelRetry = null
    const token = this.deps.token()
    if (token === null) return this.stop('failed')
    this.sent = token
    const { baseUrl, open } = this.deps
    const { sessionId, streamId, projectId } = this.target
    let socket: WebSocketLike
    try {
      socket = open(robotStreamUrl(baseUrl, sessionId, streamId))
    } catch {
      return this.lost(0)
    }
    this.socket = socket
    socket.binaryType = 'arraybuffer'
    const live = (): boolean => !this.ended && this.socket === socket
    const hello = JSON.stringify({ type: 'authenticate', token, project_id: projectId })
    socket.onopen = () => live() && (socket.send(hello), this.handlers.phase?.('open'))
    socket.onmessage = (event) => live() && this.receive(event.data)
    socket.onerror = () => live() && socket.close()
    socket.onclose = (event) => live() && this.lost(event.code)
    this.handlers.phase?.('connecting')
  }

  private receive(data: unknown): void {
    if (typeof data === 'string')
      return void (this.tally = { ...this.tally, text: this.tally.text + 1 })
    const video = this.target.kind === 'video'
    if (rsIsBuffer(data) && (video ? this.video(data) : this.scan(data)))
      return void (this.failures = 0)
    this.tally = { ...this.tally, malformed: this.tally.malformed + 1 }
    if (video) this.handlers.gap?.()
  }

  private video(frame: ArrayBuffer): boolean {
    const unit = decodeLiveUnit(frame)
    if (unit !== null) this.handlers.unit?.(unit)
    return unit !== null
  }

  private scan(frame: ArrayBuffer): boolean {
    const scan = decodeRobotScan(frame, this.deps.now())
    if (scan !== null) this.handlers.scan?.(scan)
    return scan !== null
  }

  private lost(code: number): void {
    this.socket = null
    this.handlers.gap?.()
    if (code === RS_EXPIRED_CODE) return this.expire()
    if (RS_FINAL_CODES.includes(code)) return this.stop('closed')
    this.failures += 1
    if (this.failures > RS_FAILURES_MAX) return this.stop('failed')
    this.handlers.phase?.('reconnecting')
    this.cancelRetry = this.deps.setTimer(() => this.connect(), ROBOT_RECONNECT_MS)
  }

  /** Final for this socket; the caller hears whether a token other than the one sent is held. */
  private expire(): void {
    const now = this.deps.token()
    this.stop('closed')
    this.handlers.expired?.(now !== null && now !== this.sent)
  }

  private stop(phase: RobotStreamPhase): void {
    if (this.ended) return
    this.ended = true
    this.cancelRetry?.()
    try {
      this.socket?.close(1000)
    } catch {
      // A socket that cannot close is already gone.
    }
    this.socket = null
    if (this.slotted) this.deps.slots.give(this.target.sessionId)
    this.handlers.phase?.(phase)
  }
}

/** Opens one robot stream's socket; `close()` ends it on every path (unmount, session end). */
export const openRobotStream = (
  deps: RobotStreamDeps,
  target: RobotStreamTarget,
  handlers: RobotStreamHandlers
): RobotStreamSocket => new RsStream(deps, target, handlers)

/** The browser's socket, the signed-in token, the API base and the app's socket ledger. */
export function browserRobotStreamDeps(): RobotStreamDeps {
  return {
    open: (url) => new WebSocket(url),
    token: () => useAuthStore.getState().accessToken,
    baseUrl: apiBaseUrl,
    setTimer: (fn, ms) => {
      const handle = setTimeout(fn, ms)
      return () => clearTimeout(handle)
    },
    now: () => Date.now(),
    slots: robotSocketSlots
  }
}
