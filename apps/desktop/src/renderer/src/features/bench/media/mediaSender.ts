/**
 * The media sender (SOLUSDEV-330 P5, bench-sessions.md §15): one camera stream's socket to
 * `WS /ws/v1/bench/sessions/{id}/media`. It authenticates with the first frame, opens the
 * stream with the second, then sends the camera's measure packets and, while the server
 * says a run records the session, its encoded access units. Every socket comes from an
 * injected factory and every wait from an injected timer, so tests run without either.
 * P7: it answers the server's still requests, and only those, from the camera's stills.
 */
import { benchSocketUrl } from '../benchStream'
import type { WirePacket } from './frameMeasures'
import * as still from './stillRing'

/** What the sender needs of a `WebSocket`; a real one fits. */
export interface WebSocketLike {
  binaryType: string
  readonly bufferedAmount: number
  onopen: ((event: Event) => void) | null
  onmessage: ((event: MessageEvent) => void) | null
  onclose: ((event: CloseEvent) => void) | null
  onerror: ((event: Event) => void) | null
  send(data: string | ArrayBuffer): void
  close(code?: number, reason?: string): void
}

export interface MediaSenderDeps {
  open: (url: string) => WebSocketLike
  /** Read at every attempt, so a refreshed token is the next one sent. */
  token: () => string | null
  /** Runs `fn` after `ms`; the answer cancels it. */
  setTimer: (fn: () => void, ms: number) => () => void
  /** Milliseconds, for the still answers' rate; absent: `Date.now`. */
  now?: () => number
}

export interface MediaStreamOpen {
  partId: string
  width: number
  height: number
  fps: number
}

export interface MediaUnit {
  key: boolean
  captureUs: number
  data: Uint8Array
}

/** Why the app ends a stream (bench-sessions.md §15.3): `stopped` on purpose (its part left
 * the bench, the page was left, the session went away) closes 1000; `capture_ended` (the camera
 * stopped delivering frames) closes 4000 `capture ended`, so the server tells a fault from a stop. */
export type MediaCloseReason = 'stopped' | 'capture_ended'

export interface MediaSenderState {
  phase: 'connecting' | 'open' | 'reconnecting' | 'closed' | 'failed'
  streamId: string | null
  deviceId: string | null
  recording: boolean
  closeCode: number | null
  attempt: number
}

export const SENDER_BUFFER_MAX = 4 * 1024 * 1024
/** One wait per failed attempt in a row; the last repeats. */
export const RECONNECT_BACKOFF_MS: readonly number[] = [1_000, 2_000, 4_000, 8_000, 16_000, 30_000]
/** Close codes that reconnect, as a new stream; 4422 at most three times in a row. */
export const RETRY_CODES: readonly number[] = [1006, 1011, 1013, 4401, 4422, 4429]

const UNIT_VERSION = 1
const UNIT_FLAG_KEY = 0x01
const UNIT_HEADER_BYTES = 10
/** The socket's bound on one binary frame, header included (4413 past it). */
const UNIT_MAX_BYTES = 1024 * 1024
const PACKETS_PER_FRAME = 16
const SERVER_TEXT_MAX = 16 * 1024
const OPEN_REFUSED = 4422
const OPEN_REFUSED_RETRIES = 3
const SESSION_ENDED = 1000
const CAPTURE_ENDED = 4000
const CAPTURE_ENDED_REASON = 'capture ended'
const MALFORMED = 4400
const UNAUTHENTICATED = 4401
/** A renewed stream is reconnected as a 1013 (try again later) is. */
const RENEWED = 1013
const UINT32 = 2 ** 32
const CODEC = 'avc1.42E01F'
const STILL_RATE_WINDOW_MS = 1_000

type ServerMessage =
  | { type: 'opened'; streamId: string; deviceId: string; record: boolean }
  | { type: 'record'; on: boolean }
  | { type: 'still'; request: still.StillRequest }

interface DropGroup {
  fromUs: number
  toUs: number
  count: number
}

/** The media socket's URL: the bench socket's path plus `/media`. */
export function mediaSocketUrl(base: string, sessionId: string): string {
  const url = new URL(benchSocketUrl(base, sessionId))
  url.pathname = `${url.pathname}/media`
  return url.toString()
}

/** One binary frame: version, flags (bit 0 key), the capture time as a big-endian signed
 * 64-bit count of microseconds, then the Annex-B access unit. */
export function encodeUnit(unit: MediaUnit): ArrayBuffer {
  if (!Number.isSafeInteger(unit.captureUs) || unit.captureUs < 0)
    throw new Error('Invalid capture time for a media unit')
  const buffer = new ArrayBuffer(UNIT_HEADER_BYTES + unit.data.length)
  const view = new DataView(buffer)
  view.setUint8(0, UNIT_VERSION)
  view.setUint8(1, unit.key ? UNIT_FLAG_KEY : 0)
  view.setUint32(2, Math.floor(unit.captureUs / UINT32))
  view.setUint32(6, unit.captureUs % UINT32)
  new Uint8Array(buffer, UNIT_HEADER_BYTES).set(unit.data)
  return buffer
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function boundedText(value: unknown, max: number): value is string {
  return typeof value === 'string' && value.length > 0 && value.length <= max
}

function openedOf(frame: Record<string, unknown>): ServerMessage | null {
  const { stream_id: streamId, device_id: deviceId, record } = frame
  if (!boundedText(streamId, 64) || !boundedText(deviceId, 512) || typeof record !== 'boolean')
    return null
  return { type: 'opened', streamId, deviceId, record }
}

function stillOf(frame: Record<string, unknown>): ServerMessage | null {
  const request = still.stillRequestOf(frame)
  return request === null ? null : { type: 'still', request }
}

/** The server's text frame, or null for anything else (which closes the socket). */
function serverMessage(raw: unknown): ServerMessage | null {
  if (typeof raw !== 'string' || raw.length > SERVER_TEXT_MAX) return null
  let frame: unknown
  try {
    frame = JSON.parse(raw)
  } catch {
    return null
  }
  if (!isRecord(frame)) return null
  if (frame.type === 'opened') return openedOf(frame)
  if (frame.type === 'still') return stillOf(frame)
  if (frame.type === 'record' && typeof frame.on === 'boolean')
    return { type: 'record', on: frame.on }
  return null
}

function chunks<T>(items: readonly T[], size: number): T[][] {
  const out: T[][] = []
  for (let at = 0; at < items.length; at += size) out.push(items.slice(at, at + size))
  return out
}

const INITIAL_STATE: MediaSenderState = {
  phase: 'connecting',
  streamId: null,
  deviceId: null,
  recording: false,
  closeCode: null,
  attempt: 0
}

/** One camera stream's socket. A reconnect opens a new stream; frames sent while not open
 * are dropped uncounted (the recorded video has no segment there). */
export class MediaSender {
  private current: MediaSenderState = INITIAL_STATE
  private readonly listeners = new Set<(state: MediaSenderState) => void>()
  private socket: WebSocketLike | null = null
  private cancelTimer: (() => void) | null = null
  private request: MediaStreamOpen | null = null
  private failuresInRow = 0
  private refusalsInRow = 0
  private drop: DropGroup | null = null
  /** When each still of the last second went out. */
  private stillTimes: readonly number[] = []

  constructor(
    private readonly deps: MediaSenderDeps,
    private readonly url: string,
    private readonly projectId: string,
    /** The camera's stills; null answers every request with none. */
    private readonly stills: still.StillSource | null = null
  ) {}

  get state(): MediaSenderState {
    return this.current
  }

  start(open: MediaStreamOpen): void {
    if (this.request !== null) return
    this.request = open
    this.connect()
  }

  onState(listener: (state: MediaSenderState) => void): () => void {
    this.listeners.add(listener)
    return () => {
      this.listeners.delete(listener)
    }
  }

  sendPackets(packets: readonly WirePacket[]): void {
    const socket = this.openSocket()
    if (socket === null) return
    for (const batch of chunks(packets, PACKETS_PER_FRAME))
      socket.send(JSON.stringify({ type: 'packets', packets: batch }))
  }

  /** Only while recording. Past the buffer bound (or the frame bound) units drop until the
   * next key unit, which goes out after a `gap` naming what was dropped. */
  sendUnit(unit: MediaUnit): void {
    const socket = this.openSocket()
    if (socket === null || !this.current.recording) return
    const frame = encodeUnit(unit)
    const overloaded =
      socket.bufferedAmount > SENDER_BUFFER_MAX || frame.byteLength > UNIT_MAX_BYTES
    if (overloaded || (this.drop !== null && !unit.key)) {
      this.dropped(unit.captureUs)
      return
    }
    if (this.drop !== null) socket.send(this.gapFrame(this.drop))
    this.drop = null
    socket.send(frame)
  }

  /** Ends the stream for good, saying why (`MediaCloseReason`). */
  close(reason: MediaCloseReason): void {
    this.cancelTimer?.()
    this.cancelTimer = null
    const socket = this.socket
    this.socket = null
    if (reason === 'capture_ended') socket?.close(CAPTURE_ENDED, CAPTURE_ENDED_REASON)
    else socket?.close(SESSION_ENDED)
    this.drop = null
    this.update({ phase: 'closed', streamId: null, recording: false })
  }

  /** A new stream for an open one (the camera's wall clock stepped back): the socket closes
   * 1000, so its stream row ends `closed`, and the sender reconnects as after a retried
   * close. Nothing happens unless the stream is open. */
  renew(): void {
    const socket = this.openSocket()
    if (socket === null) return
    this.socket = null
    socket.close(SESSION_ENDED)
    this.closed(RENEWED)
  }

  private openSocket(): WebSocketLike | null {
    return this.current.phase === 'open' ? this.socket : null
  }

  private dropped(captureUs: number): void {
    const drop = this.drop
    this.drop =
      drop === null
        ? { fromUs: captureUs, toUs: captureUs, count: 1 }
        : {
            fromUs: Math.min(drop.fromUs, captureUs),
            toUs: Math.max(drop.toUs, captureUs),
            count: drop.count + 1
          }
  }

  private gapFrame(drop: DropGroup): string {
    return JSON.stringify({
      type: 'gap',
      from_us: drop.fromUs,
      to_us: drop.toUs,
      count: drop.count
    })
  }

  private update(change: Partial<MediaSenderState>): void {
    this.current = { ...this.current, ...change }
    for (const listener of [...this.listeners]) listener(this.current)
  }

  private connect(): void {
    this.cancelTimer = null
    const token = this.deps.token()
    if (token === null) {
      this.update({ phase: 'failed', closeCode: UNAUTHENTICATED })
      return
    }
    const socket = this.deps.open(this.url)
    socket.binaryType = 'arraybuffer'
    this.socket = socket
    const live = (): boolean => this.socket === socket
    socket.onopen = () => {
      if (live()) this.handshake(socket, token)
    }
    socket.onmessage = (event) => {
      if (live()) this.receive(socket, event.data)
    }
    socket.onclose = (event) => {
      if (!live()) return
      this.socket = null
      this.closed(event.code)
    }
    this.update({ phase: 'connecting', streamId: null, deviceId: null, recording: false })
  }

  private handshake(socket: WebSocketLike, token: string): void {
    const open = this.request
    if (open === null) return
    socket.send(JSON.stringify({ type: 'authenticate', token, project_id: this.projectId }))
    socket.send(
      JSON.stringify({
        type: 'open',
        part_id: open.partId,
        kind: 'video',
        codec: CODEC,
        width: open.width,
        height: open.height,
        fps: open.fps,
        stills: true
      })
    )
  }

  private receive(socket: WebSocketLike, raw: unknown): void {
    const message = serverMessage(raw)
    const expected = message?.type === 'opened' ? 'connecting' : 'open'
    if (message === null || this.current.phase !== expected) {
      this.socket = null
      socket.close(MALFORMED)
      this.closed(MALFORMED)
      return
    }
    if (message.type === 'still') {
      this.answerStill(socket, message.request)
      return
    }
    this.drop = null
    if (message.type === 'record') {
      this.update({ recording: message.on })
      return
    }
    this.failuresInRow = 0
    this.refusalsInRow = 0
    const { streamId, deviceId, record } = message
    this.update({
      phase: 'open',
      streamId,
      deviceId,
      recording: record,
      closeCode: null,
      attempt: 0
    })
  }

  /** `ring` at once from the kept stills; `next` with the next tapped frame, or none after
   * `STILL_NEXT_WAIT_MS`. */
  private answerStill(socket: WebSocketLike, request: still.StillRequest): void {
    const { stills } = this
    if (stills === null || request.mode === 'ring') {
      this.sendStills(socket, request.requestId, stills?.ring(request.atUs, request.count) ?? [])
      return
    }
    void new Promise<still.StillShot | null>((resolve) => {
      const cancel = this.deps.setTimer(() => resolve(null), still.STILL_NEXT_WAIT_MS)
      const settle = (shot: still.StillShot | null): void => {
        cancel()
        resolve(shot)
      }
      stills.next(request.maxWidth, request.maxHeight).then(settle, () => settle(null))
    }).then((shot) => this.sendStills(socket, request.requestId, shot === null ? [] : [shot]))
  }

  /** Each still the rate allows and no older than `STILL_MAX_AGE_US`, then `stills_sent` with
   * how many went; nothing at all once this socket is not the open stream's. */
  private sendStills(
    socket: WebSocketLike,
    requestId: string,
    shots: readonly still.StillShot[]
  ): void {
    if (this.openSocket() !== socket) return
    const now = this.deps.now?.() ?? Date.now()
    // A second check: `captureUs` is wall time in µs on the same `Date.now` epoch as `now` (ms).
    // Across a wall clock step it does not bound a still's real age; the keeper's monotonic
    // clock does (StillKeeper.ring).
    const oldestUs = now * 1000 - still.STILL_MAX_AGE_US
    const fresh = shots.filter((shot) => shot.captureUs >= oldestUs)
    const recent = this.stillTimes.filter((at) => now - at < STILL_RATE_WINDOW_MS)
    const sent = fresh.slice(0, Math.max(0, still.STILL_ANSWERS_PER_SECOND - recent.length))
    this.stillTimes = [...recent, ...sent.map(() => now)]
    sent.forEach((shot, index) => socket.send(still.stillFrame(requestId, index, shot)))
    socket.send(JSON.stringify({ type: 'stills_sent', request_id: requestId, count: sent.length }))
  }

  private closed(code: number): void {
    this.drop = null
    const ended = { streamId: null, recording: false, closeCode: code }
    this.refusalsInRow = code === OPEN_REFUSED ? this.refusalsInRow + 1 : 0
    if (code === SESSION_ENDED) {
      this.update({ ...ended, phase: 'closed' })
      return
    }
    if (!RETRY_CODES.includes(code) || this.refusalsInRow > OPEN_REFUSED_RETRIES) {
      this.update({ ...ended, phase: 'failed' })
      return
    }
    const wait = RECONNECT_BACKOFF_MS[Math.min(this.failuresInRow, RECONNECT_BACKOFF_MS.length - 1)]
    this.failuresInRow += 1
    this.update({ ...ended, phase: 'reconnecting', attempt: this.failuresInRow })
    this.cancelTimer = this.deps.setTimer(() => this.connect(), wait)
  }
}
