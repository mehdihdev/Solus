// SOLUSDEV-330 P10-24 (spec 1.13 R5, 1.19 `robotStreamSocket.ts`): the downstream socket of one
// robot computer's stream. It sends `MediaAuthenticate` first and nothing after, reads binary
// frames only (a text frame from the server is ignored and counted), decodes `pack_unit` video
// frames and `kind u8 ‖ body` scans strictly within their bounds, reconnects at most once a
// second, and holds at most 4 sockets a session view. Every socket and timer is injected.
import { describe, expect, it, vi, type Mock } from 'vitest'
import type { WebSocketLike } from '../media/mediaSender'
import type { LiveUnit } from './liveVideo'
import {
  decodeLiveUnit,
  decodeRobotScan,
  LIVE_UNIT_MAX_BYTES,
  openRobotStream,
  ROBOT_RECONNECT_MS,
  ROBOT_SOCKETS_PER_VIEW,
  RobotSocketSlots,
  robotStreamUrl,
  type RobotStreamDeps,
  type RobotStreamPhase,
  type RobotStreamTarget
} from './robotStreamSocket'

const PROJECT = '00000000-0000-4000-8000-000000000001'
const SESSION = '00000000-0000-4000-8000-0000000000a1'
const STREAM = '00000000-0000-4000-8000-0000000000b1'

class RsFakeSocket implements WebSocketLike {
  binaryType = 'blob'
  bufferedAmount = 0
  onopen: ((event: Event) => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  onclose: ((event: CloseEvent) => void) | null = null
  onerror: ((event: Event) => void) | null = null
  readonly sent: (string | ArrayBuffer)[] = []
  closes = 0
  constructor(readonly url: string) {}
  send(data: string | ArrayBuffer): void {
    this.sent.push(data)
  }
  close(): void {
    this.closes += 1
  }
  open(): void {
    this.onopen?.(new Event('open'))
  }
  message(data: unknown): void {
    this.onmessage?.({ data } as MessageEvent)
  }
  drop(code: number): void {
    this.onclose?.({ code } as CloseEvent)
  }
}

interface RsTimer {
  fn: () => void
  ms: number
  cancelled: boolean
}

interface RsRig {
  deps: RobotStreamDeps
  sockets: RsFakeSocket[]
  timers: RsTimer[]
  units: LiveUnit[]
  phases: RobotStreamPhase[]
  handlers: {
    unit: (u: LiveUnit) => number
    gap: Mock
    scan: Mock
    phase: (p: RobotStreamPhase) => number
  }
  fire: () => void
}

function rig(options: { token?: string | null; slots?: RobotSocketSlots } = {}): RsRig {
  const sockets: RsFakeSocket[] = []
  const timers: RsTimer[] = []
  const deps: RobotStreamDeps = {
    open: (url) => {
      const socket = new RsFakeSocket(url)
      sockets.push(socket)
      return socket
    },
    token: () => (options.token === undefined ? 'tok' : options.token),
    baseUrl: 'http://localhost:8000/api/v1',
    setTimer: (fn, ms) => {
      const timer = { fn, ms, cancelled: false }
      timers.push(timer)
      return () => {
        timer.cancelled = true
      }
    },
    now: () => 5_000,
    slots: options.slots ?? new RobotSocketSlots()
  }
  const units: LiveUnit[] = []
  const phases: RobotStreamPhase[] = []
  const handlers = {
    unit: (u: LiveUnit) => units.push(u),
    gap: vi.fn(),
    scan: vi.fn(),
    phase: (p: RobotStreamPhase) => phases.push(p)
  }
  const fire = (): void => {
    const due = timers.filter((t) => !t.cancelled)
    timers.length = 0
    for (const t of due) t.fn()
  }
  return { deps, sockets, timers, units, phases, handlers, fire }
}

const target = (kind: RobotStreamTarget['kind'] = 'video'): RobotStreamTarget => ({
  projectId: PROJECT,
  sessionId: SESSION,
  streamId: STREAM,
  kind
})

/** A `pack_unit` frame: version 1, flags, capture µs i64be, then the unit. */
function unitFrame(key: boolean, captureUs: number, size = 8, version = 1): ArrayBuffer {
  const buffer = new ArrayBuffer(10 + size)
  const view = new DataView(buffer)
  view.setUint8(0, version)
  view.setUint8(1, key ? 1 : 0)
  view.setBigInt64(2, BigInt(captureUs))
  new Uint8Array(buffer, 10).fill(7)
  return buffer
}

function polarFrame(count: number, declared = count): ArrayBuffer {
  const buffer = new ArrayBuffer(1 + 12 + 4 * count)
  const view = new DataView(buffer)
  view.setUint8(0, 1)
  view.setFloat32(1, -1, true)
  view.setFloat32(5, 0.5, true)
  view.setUint32(9, declared, true)
  for (let i = 0; i < count; i += 1) view.setFloat32(13 + 4 * i, i + 1, true)
  return buffer
}

function pointsFrame(count: number): ArrayBuffer {
  const buffer = new ArrayBuffer(1 + 4 + 12 * count)
  const view = new DataView(buffer)
  view.setUint8(0, 2)
  view.setUint32(1, count, true)
  for (let i = 0; i < 3 * count; i += 1) view.setFloat32(5 + 4 * i, i, true)
  return buffer
}

describe('robotStreamUrl', () => {
  it('is the bench socket path plus the stream', () => {
    expect(robotStreamUrl('https://api.example.test/api/v1', SESSION, STREAM)).toBe(
      `wss://api.example.test/ws/v1/bench/sessions/${SESSION}/streams/${STREAM}`
    )
  })
})

describe('decodeLiveUnit', () => {
  it('reads the key flag, the capture time and the unit without copying the header', () => {
    const unit = decodeLiveUnit(unitFrame(true, 2 ** 40 + 3))
    expect(unit).toMatchObject({ key: true, captureUs: 2 ** 40 + 3 })
    expect(unit?.data).toHaveLength(8)
    expect(decodeLiveUnit(unitFrame(false, 9))?.key).toBe(false)
  })

  it.each([
    ['a header only', unitFrame(true, 1, 0)],
    ['another version', unitFrame(true, 1, 8, 2)],
    ['a negative time', unitFrame(true, -1)],
    ['a frame past the bound', unitFrame(true, 1, LIVE_UNIT_MAX_BYTES)]
  ])('refuses %s', (_name, frame) => {
    expect(decodeLiveUnit(frame)).toBeNull()
  })

  it('refuses unknown flag bits', () => {
    const frame = unitFrame(true, 1)
    new DataView(frame).setUint8(1, 0x81)
    expect(decodeLiveUnit(frame)).toBeNull()
  })
})

describe('decodeRobotScan', () => {
  it('reads a polar scan (angle min, step, count, ranges) at the arrival time', () => {
    const scan = decodeRobotScan(polarFrame(3), 42)
    expect(scan?.kind).toBe('scan')
    if (scan?.kind !== 'scan') return
    expect(Array.from(scan.angles)).toEqual([-1, -0.5, 0])
    expect(Array.from(scan.ranges)).toEqual([1, 2, 3])
    expect(scan.at).toBe(42)
  })

  it('reads a point cloud', () => {
    const scan = decodeRobotScan(pointsFrame(2), 7)
    expect(scan?.kind).toBe('points')
    if (scan?.kind === 'points') expect(scan.xyz).toHaveLength(6)
  })

  it.each([
    ['an empty frame', new ArrayBuffer(0)],
    ['an unknown kind', new Uint8Array([9, 0, 0, 0, 0]).buffer],
    ['a count that is not its length', polarFrame(3, 4)],
    ['a count past the point bound', polarFrame(0, 70_000)],
    ['a cut header', new Uint8Array([1, 0, 0]).buffer]
  ])('refuses %s', (_name, frame) => {
    expect(decodeRobotScan(frame, 0)).toBeNull()
  })
})

describe('openRobotStream: the handshake and the frames', () => {
  it('authenticates with the first frame and sends nothing else', () => {
    const r = rig()
    const stream = openRobotStream(r.deps, target(), r.handlers)
    const [socket] = r.sockets
    expect(socket.url).toBe(`ws://localhost:8000/ws/v1/bench/sessions/${SESSION}/streams/${STREAM}`)
    expect(socket.binaryType).toBe('arraybuffer')
    socket.open()
    expect(socket.sent).toHaveLength(1)
    expect(JSON.parse(socket.sent[0] as string)).toEqual({
      type: 'authenticate',
      token: 'tok',
      project_id: PROJECT
    })
    socket.message(unitFrame(true, 1))
    socket.message(unitFrame(false, 2))
    expect(socket.sent).toHaveLength(1)
    expect(r.units.map((u) => [u.key, u.captureUs])).toEqual([
      [true, 1],
      [false, 2]
    ])
    stream.close()
  })

  it('ignores and counts a text frame from the server', () => {
    const r = rig()
    const stream = openRobotStream(r.deps, target(), r.handlers)
    r.sockets[0].open()
    r.sockets[0].message('{"type":"opened"}')
    r.sockets[0].message('x')
    expect(r.units).toHaveLength(0)
    expect(stream.counts()).toMatchObject({ text: 2 })
    expect(r.sockets[0].closes).toBe(0)
    stream.close()
  })

  it('counts a malformed video frame and tells the video of the gap', () => {
    const r = rig()
    const stream = openRobotStream(r.deps, target(), r.handlers)
    r.sockets[0].open()
    r.sockets[0].message(unitFrame(true, 1, 8, 3))
    r.sockets[0].message(new Uint8Array([1]).buffer)
    expect(r.units).toHaveLength(0)
    expect(r.handlers.gap).toHaveBeenCalledTimes(2)
    expect(stream.counts()).toMatchObject({ malformed: 2 })
    stream.close()
  })

  it('hands scans of a scan stream to the scan handler', () => {
    const r = rig()
    const stream = openRobotStream(r.deps, target('scan'), r.handlers)
    r.sockets[0].open()
    r.sockets[0].message(polarFrame(4))
    r.sockets[0].message(polarFrame(2, 3))
    expect(r.handlers.scan).toHaveBeenCalledTimes(1)
    expect(r.handlers.scan.mock.calls[0][0]).toMatchObject({ kind: 'scan', at: 5_000 })
    expect(stream.counts()).toMatchObject({ malformed: 1 })
    stream.close()
  })

  it('opens no socket without a token', () => {
    const r = rig({ token: null })
    openRobotStream(r.deps, target(), r.handlers)
    expect(r.sockets).toHaveLength(0)
    expect(r.phases).toContain('failed')
  })
})

describe('openRobotStream: reconnects and end paths', () => {
  it('reconnects at most once a second after a loss', () => {
    const r = rig()
    const stream = openRobotStream(r.deps, target(), r.handlers)
    r.sockets[0].open()
    r.sockets[0].drop(1006)
    expect(r.sockets).toHaveLength(1)
    expect(r.timers.map((t) => t.ms)).toEqual([ROBOT_RECONNECT_MS])
    expect(r.handlers.gap).toHaveBeenCalled()
    r.fire()
    expect(r.sockets).toHaveLength(2)
    r.sockets[1].drop(1011)
    expect(r.timers.every((t) => t.ms >= ROBOT_RECONNECT_MS)).toBe(true)
    stream.close()
  })

  it('stops after five losses in a row with no frame between them', () => {
    const r = rig()
    openRobotStream(r.deps, target(), r.handlers)
    for (let i = 0; i < 8; i += 1) {
      r.sockets[r.sockets.length - 1].drop(1006)
      r.fire()
    }
    expect(r.sockets.length).toBeLessThanOrEqual(6)
    expect(r.phases[r.phases.length - 1]).toBe('failed')
  })

  it.each([1000, 1008, 4400, 4401, 4403, 4404])(
    'does not reconnect after close code %i',
    (code) => {
      const r = rig()
      openRobotStream(r.deps, target(), r.handlers)
      r.sockets[0].drop(code)
      expect(r.timers).toHaveLength(0)
      expect(r.phases[r.phases.length - 1]).toBe('closed')
    }
  )

  it('close() closes the socket, cancels a pending reconnect and ignores later frames', () => {
    const r = rig()
    const stream = openRobotStream(r.deps, target(), r.handlers)
    const first = r.sockets[0]
    first.drop(1006)
    stream.close()
    expect(r.timers.every((t) => t.cancelled)).toBe(true)
    r.fire()
    expect(r.sockets).toHaveLength(1)
    const again = rig()
    const live = openRobotStream(again.deps, target(), again.handlers)
    again.sockets[0].open()
    live.close()
    live.close()
    expect(again.sockets[0].closes).toBe(1)
    again.sockets[0].message(unitFrame(true, 1))
    expect(again.units).toHaveLength(0)
  })
})

// P10 review round 1: 4401 stays final for the socket, but it tells the caller the token expired
// and whether a fresher one is held now (the token itself never leaves the socket).
describe('openRobotStream: an expired token', () => {
  it('tells the caller a 4401 is an expired token, and whether a fresher one is held', () => {
    let token = 'tok-1'
    const r = rig()
    const deps = { ...r.deps, token: () => token }
    const expired = vi.fn()
    openRobotStream(deps, target(), { ...r.handlers, expired })
    r.sockets[0].drop(4401)
    expect(expired).toHaveBeenCalledWith(false)
    expect(r.phases[r.phases.length - 1]).toBe('closed')
    openRobotStream(deps, target(), { ...r.handlers, expired })
    token = 'tok-2' // refreshed after the socket sent tok-1, before the server closed it
    r.sockets[1].drop(4401)
    expect(expired).toHaveBeenLastCalledWith(true)
    expect(r.timers).toHaveLength(0)
  })

  it.each([1000, 1006, 4403, 4404])('calls no token expiry on close code %i', (code) => {
    const r = rig()
    const expired = vi.fn()
    openRobotStream(r.deps, target(), { ...r.handlers, expired })
    r.sockets[0].drop(code)
    expect(expired).not.toHaveBeenCalled()
  })
})

describe('openRobotStream: at most 4 sockets a session view', () => {
  it('refuses the fifth socket of one view and frees a slot on close', () => {
    const slots = new RobotSocketSlots()
    const r = rig({ slots })
    const streams = Array.from({ length: ROBOT_SOCKETS_PER_VIEW + 1 }, () =>
      openRobotStream(r.deps, target(), r.handlers)
    )
    expect(r.sockets).toHaveLength(ROBOT_SOCKETS_PER_VIEW)
    expect(r.phases).toContain('full')
    streams[0].close()
    expect(slots.count(SESSION)).toBe(ROBOT_SOCKETS_PER_VIEW - 1)
    openRobotStream(r.deps, target(), r.handlers)
    expect(r.sockets).toHaveLength(ROBOT_SOCKETS_PER_VIEW + 1)
    for (const stream of streams) stream.close()
  })

  it('counts a view per session, and frees the slot of a stream that stopped on its own', () => {
    const slots = new RobotSocketSlots(1)
    const r = rig({ slots })
    openRobotStream(r.deps, target(), r.handlers)
    openRobotStream(r.deps, { ...target(), sessionId: STREAM }, r.handlers)
    expect(r.sockets).toHaveLength(2)
    r.sockets[0].drop(4403)
    expect(slots.count(SESSION)).toBe(0)
  })
})
