import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { WirePacket } from './frameMeasures'
import { STILL_MAX_AGE_US, type StillShot, type StillSource } from './stillRing'
import {
  MediaSender,
  RECONNECT_BACKOFF_MS,
  RETRY_CODES,
  SENDER_BUFFER_MAX,
  encodeUnit,
  mediaSocketUrl,
  type MediaSenderState,
  type WebSocketLike
} from './mediaSender'

class FakeMediaSocket implements WebSocketLike {
  binaryType = 'blob'
  bufferedAmount = 0
  onopen: ((event: Event) => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  onclose: ((event: CloseEvent) => void) | null = null
  onerror: ((event: Event) => void) | null = null
  readonly sent: (string | ArrayBuffer)[] = []
  closedWith: number | null = null
  closedReason: string | undefined = undefined

  constructor(readonly url: string) {}

  send(data: string | ArrayBuffer): void {
    this.sent.push(data)
  }

  close(code?: number, reason?: string): void {
    this.closedWith = code ?? 1005
    this.closedReason = reason
  }

  connect(): void {
    this.onopen?.(new Event('open'))
  }

  receive(data: unknown): void {
    this.onmessage?.(new MessageEvent('message', { data }))
  }

  serverCloses(code: number): void {
    this.onclose?.(new CloseEvent('close', { code }))
  }

  texts(): Record<string, unknown>[] {
    return this.sent
      .filter((item): item is string => typeof item === 'string')
      .map((item) => JSON.parse(item) as Record<string, unknown>)
  }

  binaries(): Uint8Array[] {
    return this.sent
      .filter((item): item is ArrayBuffer => item instanceof ArrayBuffer)
      .map((item) => new Uint8Array(item))
  }
}

interface FakeTimer {
  fn: () => void
  ms: number
  cancelled: boolean
}

const URL_ = 'ws://localhost:8000/ws/v1/bench/sessions/s-1/media'
const PROJECT = 'p-1'
const OPEN = { partId: 'part-1', width: 640, height: 360, fps: 15 }

let sockets: FakeMediaSocket[]
let timers: FakeTimer[]
let tokens: (string | null)[]
let nowMs: number

function makeSender(stills: StillSource | null = null): MediaSender {
  return new MediaSender(
    {
      open: (url) => {
        const socket = new FakeMediaSocket(url)
        sockets.push(socket)
        return socket
      },
      token: () => (tokens.length > 1 ? (tokens.shift() ?? null) : (tokens[0] ?? null)),
      setTimer: (fn, ms) => {
        const timer = { fn, ms, cancelled: false }
        timers.push(timer)
        return () => {
          timer.cancelled = true
        }
      },
      now: () => nowMs
    },
    URL_,
    PROJECT,
    stills
  )
}

function last(): FakeMediaSocket {
  return sockets[sockets.length - 1]
}

function opened(socket: FakeMediaSocket, streamId: string, record = false): void {
  socket.receive(
    JSON.stringify({ type: 'opened', stream_id: streamId, device_id: 'usb:CAM', record })
  )
}

function runTimer(): FakeTimer {
  const timer = timers[timers.length - 1]
  if (!timer.cancelled) timer.fn()
  return timer
}

function started(
  record = false,
  stills: StillSource | null = null
): { sender: MediaSender; socket: FakeMediaSocket } {
  const sender = makeSender(stills)
  sender.start(OPEN)
  const socket = last()
  socket.connect()
  opened(socket, 'stream-1', record)
  return { sender, socket }
}

function unit(
  key: boolean,
  captureUs: number
): { key: boolean; captureUs: number; data: Uint8Array } {
  return { key, captureUs, data: Uint8Array.from([0, 0, 1, key ? 0x65 : 0x41, 0x88]) }
}

const packet: WirePacket = {
  schema_version: 1,
  device_id: 'usb:CAM',
  ts_us: 1,
  seq: 0,
  values: { brightness: 50 },
  units: { brightness: '%' }
}

beforeEach(() => {
  sockets = []
  timers = []
  tokens = ['token-1']
  nowMs = 1_700_000_000_000
})

describe('mediaSocketUrl', () => {
  it('builds the media path beside the bench socket and keeps a proxy prefix', () => {
    expect(mediaSocketUrl('https://example.test/proxy/api/v1', 's 1')).toBe(
      'wss://example.test/proxy/ws/v1/bench/sessions/s%201/media'
    )
    expect(mediaSocketUrl('http://localhost:8000/api/v1/?token=x#h', 's-1')).toBe(URL_)
  })

  it('refuses a base that is not http', () => {
    expect(() => mediaSocketUrl('ftp://example.test', 's')).toThrow()
  })
})

describe('encodeUnit', () => {
  it('writes version, flags, the big-endian capture time and the payload', () => {
    const bytes = new Uint8Array(
      encodeUnit({ key: true, captureUs: 0x0102030405, data: Uint8Array.from([0, 0, 1, 0x65]) })
    )
    expect(Array.from(bytes)).toEqual([1, 1, 0, 0, 0, 1, 2, 3, 4, 5, 0, 0, 1, 0x65])
  })

  it('clears the key flag for a delta unit and carries the largest safe time', () => {
    const bytes = new Uint8Array(
      encodeUnit({ key: false, captureUs: Number.MAX_SAFE_INTEGER, data: Uint8Array.from([9]) })
    )
    expect(Array.from(bytes)).toEqual([1, 0, 0x00, 0x1f, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 9])
  })

  it('refuses a capture time that is negative, fractional or unsafe', () => {
    const data = Uint8Array.from([1])
    expect(() => encodeUnit({ key: true, captureUs: -1, data })).toThrow()
    expect(() => encodeUnit({ key: true, captureUs: 1.5, data })).toThrow()
    expect(() => encodeUnit({ key: true, captureUs: 2 ** 60, data })).toThrow()
  })
})

describe('MediaSender: the handshake', () => {
  it('opens the url as arraybuffer, authenticates first and opens second', () => {
    const sender = makeSender()
    sender.start(OPEN)
    const socket = last()
    expect(socket.url).toBe(URL_)
    expect(socket.binaryType).toBe('arraybuffer')
    expect(socket.sent).toEqual([])
    socket.connect()
    expect(socket.texts()).toEqual([
      { type: 'authenticate', token: 'token-1', project_id: PROJECT },
      {
        type: 'open',
        part_id: 'part-1',
        kind: 'video',
        codec: 'avc1.42E01F',
        width: 640,
        height: 360,
        fps: 15,
        stills: true
      }
    ])
  })

  it('sends no binary and no packets before opened', () => {
    const sender = makeSender()
    sender.start(OPEN)
    const socket = last()
    socket.connect()
    sender.sendUnit(unit(true, 10))
    sender.sendPackets([packet])
    expect(socket.sent).toHaveLength(2)
  })

  it('reads failed and opens nothing with no token', () => {
    tokens = [null]
    const sender = makeSender()
    sender.start(OPEN)
    expect(sockets).toHaveLength(0)
    expect(sender.state.phase).toBe('failed')
  })
})

describe('MediaSender: packets and units', () => {
  it('sends packets once open, sixteen to a frame', () => {
    const { sender, socket } = started()
    sender.sendPackets([])
    sender.sendPackets(Array.from({ length: 20 }, (_, seq) => ({ ...packet, seq })))
    const frames = socket.texts().slice(2)
    expect(frames.map((frame) => frame.type)).toEqual(['packets', 'packets'])
    expect(frames.map((frame) => (frame.packets as unknown[]).length)).toEqual([16, 4])
  })

  it('sends units only while the server says record', () => {
    const { sender, socket } = started()
    sender.sendUnit(unit(true, 1))
    expect(socket.binaries()).toHaveLength(0)
    socket.receive(JSON.stringify({ type: 'record', on: true }))
    sender.sendUnit(unit(true, 2))
    sender.sendUnit(unit(false, 3))
    socket.receive(JSON.stringify({ type: 'record', on: false }))
    sender.sendUnit(unit(false, 4))
    expect(socket.binaries().map((bytes) => bytes[9])).toEqual([2, 3])
  })

  it('sends units at once when opened says record', () => {
    const { sender, socket } = started(true)
    sender.sendUnit(unit(true, 7))
    expect(socket.binaries()).toHaveLength(1)
  })

  it('above the buffer bound drops to the next key and sends the gap first', () => {
    const { sender, socket } = started(true)
    socket.bufferedAmount = SENDER_BUFFER_MAX
    sender.sendUnit(unit(true, 50))
    socket.bufferedAmount = SENDER_BUFFER_MAX + 1
    sender.sendUnit(unit(false, 100))
    sender.sendUnit(unit(false, 200))
    sender.sendUnit(unit(true, 300))
    socket.bufferedAmount = 0
    sender.sendUnit(unit(false, 400))
    sender.sendUnit(unit(true, 500))
    expect(socket.binaries().map((bytes) => bytes[9])).toEqual([50, 500 & 0xff])
    expect(socket.texts().slice(2)).toEqual([{ type: 'gap', from_us: 100, to_us: 400, count: 4 }])
    const order = socket.sent.slice(2).map((item) => (typeof item === 'string' ? 'gap' : 'unit'))
    expect(order).toEqual(['unit', 'gap', 'unit'])
  })

  it('forgets a drop on record off', () => {
    const { sender, socket } = started(true)
    socket.bufferedAmount = SENDER_BUFFER_MAX + 1
    sender.sendUnit(unit(false, 100))
    socket.receive(JSON.stringify({ type: 'record', on: false }))
    socket.receive(JSON.stringify({ type: 'record', on: true }))
    socket.bufferedAmount = 0
    sender.sendUnit(unit(true, 200))
    expect(socket.texts().slice(2)).toEqual([])
    expect(socket.binaries()).toHaveLength(1)
  })
})

describe('MediaSender: state', () => {
  it('follows opened, record and the close code', () => {
    const sender = makeSender()
    const seen: MediaSenderState[] = []
    const stop = sender.onState((state) => seen.push(state))
    sender.start(OPEN)
    const socket = last()
    socket.connect()
    opened(socket, 'stream-1')
    socket.receive(JSON.stringify({ type: 'record', on: true }))
    socket.serverCloses(1000)
    expect(seen.map((state) => [state.phase, state.recording])).toEqual([
      ['connecting', false],
      ['open', false],
      ['open', true],
      ['closed', false]
    ])
    expect(seen[1]).toMatchObject({ streamId: 'stream-1', deviceId: 'usb:CAM', attempt: 0 })
    expect(seen[3]).toMatchObject({ closeCode: 1000, streamId: null })
    expect(timers).toHaveLength(0)
    stop()
    sender.close('stopped')
    expect(seen).toHaveLength(4)
  })

  it.each([
    ['an unknown type', JSON.stringify({ type: 'telemetry' })],
    ['text that is not JSON', 'not json'],
    ['a binary frame', new ArrayBuffer(4)],
    ['an opened without a stream id', JSON.stringify({ type: 'opened', record: false })],
    ['a record without on', JSON.stringify({ type: 'record' })]
  ])('closes 4400 on %s from the server', (_, data) => {
    const sender = makeSender()
    sender.start(OPEN)
    const socket = last()
    socket.connect()
    opened(socket, 'stream-1')
    socket.receive(data)
    expect(socket.closedWith).toBe(4400)
    expect(sender.state).toMatchObject({ phase: 'failed', closeCode: 4400 })
    expect(timers).toHaveLength(0)
    socket.serverCloses(4400)
    expect(sockets).toHaveLength(1)
  })

  it('closes 4400 on a record before opened', () => {
    const sender = makeSender()
    sender.start(OPEN)
    last().connect()
    last().receive(JSON.stringify({ type: 'record', on: true }))
    expect(last().closedWith).toBe(4400)
    expect(sender.state.phase).toBe('failed')
  })
})

describe('MediaSender: reconnect', () => {
  it('reconnects after 4401 in 1 s with the token read again, as a new stream', () => {
    tokens = ['token-1', 'token-2']
    const { sender, socket } = started(true)
    socket.serverCloses(4401)
    expect(sender.state).toMatchObject({
      phase: 'reconnecting',
      recording: false,
      streamId: null,
      closeCode: 4401,
      attempt: 1
    })
    sender.sendPackets([packet])
    sender.sendUnit(unit(true, 9))
    expect(socket.sent).toHaveLength(2)
    expect(runTimer().ms).toBe(1_000)
    const next = last()
    expect(next).not.toBe(socket)
    next.connect()
    expect(next.texts()[0]).toEqual({ type: 'authenticate', token: 'token-2', project_id: PROJECT })
    opened(next, 'stream-2')
    expect(sender.state).toMatchObject({ phase: 'open', streamId: 'stream-2', recording: false })
  })

  it('backs off 1, 2 and 4 s on 1006 and an opened resets it', () => {
    const { sender, socket } = started()
    socket.serverCloses(1006)
    expect(runTimer().ms).toBe(1_000)
    last().serverCloses(1006)
    expect(runTimer().ms).toBe(2_000)
    last().serverCloses(1006)
    expect(sender.state.attempt).toBe(3)
    expect(runTimer().ms).toBe(4_000)
    last().connect()
    opened(last(), 'stream-2')
    expect(sender.state.attempt).toBe(0)
    last().serverCloses(1006)
    expect(runTimer().ms).toBe(1_000)
  })

  it('repeats the last backoff step', () => {
    const { socket } = started()
    socket.serverCloses(1011)
    const waits: number[] = []
    for (let step = 0; step < 8; step += 1) {
      waits.push(runTimer().ms)
      last().serverCloses(1013)
    }
    expect(waits).toEqual([...RECONNECT_BACKOFF_MS, 30_000, 30_000])
  })

  it('retries three 4422 in a row and reads failed on the fourth', () => {
    const { sender, socket } = started()
    socket.serverCloses(4422)
    for (let step = 0; step < 3; step += 1) {
      runTimer()
      last().connect()
      if (step < 2) last().serverCloses(4422)
    }
    expect(sockets).toHaveLength(4)
    expect(sender.state.phase).toBe('connecting')
    last().serverCloses(4422)
    expect(sender.state).toMatchObject({ phase: 'failed', closeCode: 4422 })
    expect(timers).toHaveLength(3)
  })

  it('reconnects on every retry code', () => {
    expect(RETRY_CODES).toEqual([1006, 1011, 1013, 4401, 4422, 4429])
    for (const code of RETRY_CODES) {
      timers = []
      const { sender, socket } = started()
      socket.serverCloses(code)
      expect(sender.state.phase).toBe('reconnecting')
      expect(timers).toHaveLength(1)
    }
  })
})

// Entry 18: the camera's wall clock stepped back; a new stream starts its own times.
describe('MediaSender: renew', () => {
  it('renew closes the open socket with 1000 and reconnects in 1 s as a new stream', () => {
    const { sender, socket } = started(true)
    sender.renew()
    expect(socket.closedWith).toBe(1000)
    expect(sender.state).toMatchObject({ phase: 'reconnecting', streamId: null, recording: false })
    sender.sendPackets([packet])
    expect(socket.texts()).toHaveLength(2)
    socket.serverCloses(1000)
    expect(sender.state.phase).toBe('reconnecting')
    expect(runTimer().ms).toBe(1_000)
    last().connect()
    opened(last(), 'stream-2', true)
    expect(sockets).toHaveLength(2)
    expect(sender.state).toMatchObject({ phase: 'open', streamId: 'stream-2', attempt: 0 })
  })

  it('renew does nothing unless the stream is open', () => {
    const sender = makeSender()
    sender.renew()
    sender.start(OPEN)
    sender.renew()
    expect(sender.state.phase).toBe('connecting')
    sender.close('stopped')
    sender.renew()
    expect(sender.state.phase).toBe('closed')
    expect(sockets).toHaveLength(1)
    expect(timers).toHaveLength(0)
  })
})

describe('MediaSender: no reconnect', () => {
  it.each([4400, 4403, 4404, 4409, 4413])('reads failed on %i with no new socket', (code) => {
    const { sender, socket } = started()
    socket.serverCloses(code)
    expect(sender.state).toMatchObject({ phase: 'failed', closeCode: code })
    expect(timers).toHaveLength(0)
    expect(sockets).toHaveLength(1)
  })

  it('opens nothing when closed during a backoff', () => {
    const { sender, socket } = started()
    socket.serverCloses(1006)
    sender.close('stopped')
    expect(timers[0].cancelled).toBe(true)
    runTimer()
    expect(sockets).toHaveLength(1)
    expect(sender.state.phase).toBe('closed')
  })

  it('closes an open socket with 1000 and ignores its later close', () => {
    const { sender, socket } = started()
    sender.close('stopped')
    expect(socket.closedWith).toBe(1000)
    expect(sender.state).toMatchObject({ phase: 'closed', streamId: null })
    socket.serverCloses(1006)
    expect(timers).toHaveLength(0)
    expect(sender.state.phase).toBe('closed')
  })
})

// Ruling D4.4 (R16): the server tells a deliberate stop (1000) from a capture that ended (4000).
describe('MediaSender: why it closes', () => {
  it('a deliberate close sends 1000 with no reason', () => {
    const { sender, socket } = started(true)
    sender.close('stopped')
    expect(socket.closedWith).toBe(1000)
    expect(socket.closedReason).toBeUndefined()
  })

  it("a capture that ended closes 4000 'capture ended' and opens nothing again", () => {
    const { sender, socket } = started(true)
    sender.close('capture_ended')
    expect(socket.closedWith).toBe(4000)
    expect(socket.closedReason).toBe('capture ended')
    expect(sender.state).toMatchObject({ phase: 'closed', streamId: null, recording: false })
    socket.serverCloses(4000)
    expect(timers).toHaveLength(0)
    expect(sockets).toHaveLength(1)
  })

  it('a capture that ended during a backoff cancels it and opens nothing', () => {
    const { sender, socket } = started()
    socket.serverCloses(1006)
    sender.close('capture_ended')
    expect(timers[0].cancelled).toBe(true)
    runTimer()
    expect(sockets).toHaveLength(1)
    expect(sender.state.phase).toBe('closed')
  })

  it('renew closes 1000 with no reason', () => {
    const { sender, socket } = started(true)
    sender.renew()
    expect(socket.closedWith).toBe(1000)
    expect(socket.closedReason).toBeUndefined()
  })
})

// P7-16 (1.6, 1.16): the server's still request and the app's answer.
const REQUEST_ID = '01020304-0506-0708-090a-0b0c0d0e0f10'
const MOMENT_US = 1_700_000_000_000_000

const still = (captureUs: number): StillShot => ({
  captureUs,
  jpeg: Uint8Array.from([0xff, 0xd8, 0xff, 0xd9]),
  width: 640,
  height: 360
})

interface FakeStills extends StillSource {
  ring: ReturnType<typeof vi.fn<StillSource['ring']>>
  next: ReturnType<typeof vi.fn<StillSource['next']>>
}

function fakeStills(kept: StillShot[], next?: Promise<StillShot | null>): FakeStills {
  return {
    ring: vi.fn((_atUs: number, count: number) => kept.slice(0, count)),
    next: vi.fn(() => next ?? new Promise<StillShot | null>(() => undefined))
  }
}

function ask(change: Record<string, unknown> = {}): string {
  return JSON.stringify({
    type: 'still',
    request_id: REQUEST_ID,
    mode: 'ring',
    at_us: MOMENT_US,
    count: 3,
    max_width: 640,
    max_height: 360,
    ...change
  })
}

/** The socket's frames after the handshake, a still as `still:<index>`, a text by its type. */
function answers(socket: FakeMediaSocket): string[] {
  return socket.sent.slice(2).map((item) => {
    if (typeof item === 'string') return String((JSON.parse(item) as { type: string }).type)
    const bytes = new Uint8Array(item)
    return bytes[0] === 2 ? `still:${bytes[1]}` : `unit:${bytes[0]}`
  })
}

async function settled(): Promise<void> {
  for (let tick = 0; tick < 4; tick += 1) await Promise.resolve()
}

describe('MediaSender: still requests', () => {
  it('answers a ring request with its stills, then stills_sent with the count', () => {
    const stills = fakeStills([still(MOMENT_US), still(MOMENT_US + 1)])
    const { socket } = started(false, stills)
    socket.receive(ask({ count: 2 }))
    expect(stills.ring).toHaveBeenCalledWith(MOMENT_US, 2)
    expect(answers(socket)).toEqual(['still:0', 'still:1', 'stills_sent'])
    expect(socket.texts().at(-1)).toEqual({
      type: 'stills_sent',
      request_id: REQUEST_ID,
      count: 2
    })
    const first = socket.binaries()[0]
    expect(Array.from(first.slice(2, 18))).toEqual(Array.from({ length: 16 }, (_, at) => at + 1))
    expect(first.byteLength).toBe(26 + 4)
  })

  it('answers count 0 with an empty ring, and with no stills at all', () => {
    const { socket } = started(false, fakeStills([]))
    socket.receive(ask())
    expect(answers(socket)).toEqual(['stills_sent'])
    expect(socket.texts().at(-1)?.count).toBe(0)
    const bare = started().socket
    bare.receive(ask({ mode: 'next', count: 1 }))
    expect(bare.texts().at(-1)).toMatchObject({ type: 'stills_sent', count: 0 })
  })

  it('answers a next request with the next tapped frame, once it comes', async () => {
    let give: (shot: StillShot | null) => void = () => undefined
    const next = new Promise<StillShot | null>((resolve) => (give = resolve))
    const stills = fakeStills([], next)
    const { socket } = started(false, stills)
    socket.receive(ask({ mode: 'next', count: 1, max_width: 320, max_height: 180 }))
    expect(stills.next).toHaveBeenCalledWith(320, 180)
    expect(answers(socket)).toEqual([])
    give(still(MOMENT_US))
    await settled()
    expect(answers(socket)).toEqual(['still:0', 'stills_sent'])
    expect(timers[0].cancelled).toBe(true)
  })

  it('a next with no frame in 1.5 s answers count 0, and a late frame sends nothing', async () => {
    let give: (shot: StillShot | null) => void = () => undefined
    const next = new Promise<StillShot | null>((resolve) => (give = resolve))
    const { socket } = started(false, fakeStills([], next))
    socket.receive(ask({ mode: 'next', count: 1 }))
    expect(runTimer().ms).toBe(1_500)
    await settled()
    give(still(MOMENT_US))
    await settled()
    expect(answers(socket)).toEqual(['stills_sent'])
    expect(socket.texts().at(-1)?.count).toBe(0)
  })

  it('a next answered after its socket closed sends nothing', async () => {
    let give: (shot: StillShot | null) => void = () => undefined
    const next = new Promise<StillShot | null>((resolve) => (give = resolve))
    const { sender, socket } = started(false, fakeStills([], next))
    socket.receive(ask({ mode: 'next', count: 1 }))
    sender.close('stopped')
    give(still(MOMENT_US))
    await settled()
    expect(answers(socket)).toEqual([])
  })
})

describe('MediaSender: still answers are bounded and asked for', () => {
  it('sends at most 4 stills a second; the count says what went', () => {
    const kept = [still(MOMENT_US), still(MOMENT_US + 1), still(MOMENT_US + 2)]
    const { socket } = started(false, fakeStills(kept))
    socket.receive(ask())
    nowMs += 999
    socket.receive(ask())
    socket.receive(ask())
    expect(answers(socket)).toEqual([
      'still:0',
      'still:1',
      'still:2',
      'stills_sent',
      'still:0',
      'stills_sent',
      'stills_sent'
    ])
    expect(socket.texts().map((text) => text.count)).toEqual([undefined, undefined, 3, 1, 0])
    // A second on, the first three are out of the window; the fourth is not.
    nowMs += 1
    socket.receive(ask())
    expect(socket.texts().at(-1)?.count).toBe(3)
    socket.receive(ask())
    expect(socket.texts().at(-1)?.count).toBe(0)
  })

  it('a still request leaves a unit drop to its key unit', () => {
    const { sender, socket } = started(true, fakeStills([]))
    socket.bufferedAmount = SENDER_BUFFER_MAX + 1
    sender.sendUnit(unit(false, 100))
    socket.bufferedAmount = 0
    socket.receive(ask())
    sender.sendUnit(unit(true, 200))
    expect(answers(socket)).toEqual(['stills_sent', 'gap', 'unit:1'])
  })
})

describe('MediaSender: still requests refused, and none unasked', () => {
  it.each([
    ['a count of 4', { count: 4 }],
    ['a count of 0', { count: 0 }],
    ['800 x 600', { max_width: 800, max_height: 600 }],
    ['a malformed id', { request_id: 'not-a-uuid' }],
    ['an unknown mode', { mode: 'stream' }]
  ])('closes 4400 on a still request with %s, as on an unknown message', (_, change) => {
    const stills = fakeStills([still(MOMENT_US)])
    const { sender, socket } = started(false, stills)
    socket.receive(ask(change))
    expect(socket.closedWith).toBe(4400)
    expect(sender.state).toMatchObject({ phase: 'failed', closeCode: 4400 })
    expect(answers(socket)).toEqual([])
    expect(stills.ring).not.toHaveBeenCalled()
  })

  it('closes 4400 on a still request before opened', () => {
    const stills = fakeStills([still(MOMENT_US)])
    const sender = makeSender(stills)
    sender.start(OPEN)
    last().connect()
    last().receive(ask())
    expect(last().closedWith).toBe(4400)
    expect(sender.state.phase).toBe('failed')
    expect(stills.ring).not.toHaveBeenCalled()
  })

  it('never sends a still without a request, over a whole session', () => {
    const stills = fakeStills([still(MOMENT_US)])
    const { sender, socket } = started(true, stills)
    sender.sendPackets([packet])
    sender.sendUnit(unit(true, 10))
    socket.receive(JSON.stringify({ type: 'record', on: false }))
    sender.renew()
    runTimer()
    last().connect()
    opened(last(), 'stream-2', true)
    sender.sendUnit(unit(true, 20))
    last().serverCloses(1006)
    runTimer()
    last().connect()
    opened(last(), 'stream-3')
    sender.close('stopped')
    const everything = sockets.flatMap((each) => answers(each))
    expect(everything.some((item) => item.startsWith('still'))).toBe(false)
    expect(stills.ring).not.toHaveBeenCalled()
    expect(stills.next).not.toHaveBeenCalled()
  })
})

// P7 review round 1: the server refuses (and counts) a still older than its 5 s, and closes the
// socket 4429 past 8; the app never sends one it would refuse.
describe('MediaSender: a still older than the age bound is never sent', () => {
  const boundMs = STILL_MAX_AGE_US / 1000

  it('mirrors the server with a margin: under its 5 s, by no more than a second', () => {
    expect(STILL_MAX_AGE_US).toBeLessThan(5_000_000)
    expect(STILL_MAX_AGE_US).toBeGreaterThanOrEqual(4_000_000)
  })

  it('a frozen camera answers count 0, and three ring requests in a row send no still', () => {
    const kept = [still(MOMENT_US - 2_000_000), still(MOMENT_US - 1_000_000), still(MOMENT_US)]
    const { socket } = started(false, fakeStills(kept))
    nowMs += boundMs + 1
    for (let ask_ = 0; ask_ < 3; ask_ += 1) {
      socket.receive(ask({ at_us: nowMs * 1000 }))
      nowMs += 5_000
    }
    expect(answers(socket)).toEqual(['stills_sent', 'stills_sent', 'stills_sent'])
    expect(socket.texts().map((text) => text.count)).toEqual([undefined, undefined, 0, 0, 0])
    expect(socket.closedWith).toBeNull()
  })

  it('a fresh still (inside the bound) is still sent, with the request id; a stale one is left out', () => {
    const kept = [still(MOMENT_US - 1), still(MOMENT_US)]
    const { socket } = started(false, fakeStills(kept))
    nowMs += boundMs
    socket.receive(ask())
    expect(answers(socket)).toEqual(['still:0', 'stills_sent'])
    expect(socket.texts().at(-1)).toEqual({ type: 'stills_sent', request_id: REQUEST_ID, count: 1 })
    const sent = new DataView(socket.binaries()[0].buffer)
    expect(sent.getBigInt64(18)).toBe(BigInt(MOMENT_US))
    expect(Array.from(socket.binaries()[0].slice(2, 18))).toEqual(
      Array.from({ length: 16 }, (_, at) => at + 1)
    )
  })

  it('a next answer older than the bound is not sent either', async () => {
    const { socket } = started(false, fakeStills([], Promise.resolve(still(MOMENT_US))))
    nowMs += boundMs + 1
    socket.receive(ask({ mode: 'next', count: 1 }))
    await settled()
    expect(answers(socket)).toEqual(['stills_sent'])
    expect(socket.texts().at(-1)?.count).toBe(0)
  })
})
