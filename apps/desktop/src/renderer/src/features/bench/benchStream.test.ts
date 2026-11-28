import { readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, it, vi } from 'vitest'
import {
  benchFrameKind,
  benchSocketUrl,
  connectBenchStream,
  decodeBenchFrame,
  isBenchHeartbeat
} from './benchStream'

const STREAM_FIXTURES = path.join(
  path.dirname(fileURLToPath(import.meta.url)),
  '__fixtures__',
  'stream'
)
const streamFixture = (name: string): string =>
  readFileSync(path.join(STREAM_FIXTURES, name), 'utf8')
it('keeps proxy prefix and never puts credentials in the socket URL', () => {
  expect(benchSocketUrl('https://example.test/proxy/api/v1', 'session')).toBe(
    'wss://example.test/proxy/ws/v1/bench/sessions/session'
  )
  expect(benchSocketUrl('http://localhost:8000/api/v1/', 'session')).toBe(
    'ws://localhost:8000/ws/v1/bench/sessions/session'
  )
})
const frame = {
  type: 'telemetry',
  project_id: 'p',
  session_id: 's',
  devices: [
    {
      device_id: 'd',
      resolved_entity_id: 'entity',
      signals: [
        {
          signal: 'position',
          points: [{ timestamp: '2026-09-16T00:00:00Z', value: 1, unit: 'rad' }]
        }
      ]
    }
  ]
}
it('accepts bounded frames only for the requested project and session', () => {
  expect(decodeBenchFrame(JSON.stringify(frame), 'p', 's')[0].signals[0].points[0].unit).toBe('rad')
  expect(() => decodeBenchFrame(JSON.stringify(frame), 'other', 's')).toThrow()
  expect(() => decodeBenchFrame(JSON.stringify(frame), 'p', 'other')).toThrow()
  expect(() => decodeBenchFrame('invalid', 'p', 's')).toThrow()
  expect(() =>
    decodeBenchFrame(
      JSON.stringify({ ...frame, devices: [frame.devices[0], frame.devices[0]] }),
      'p',
      's'
    )
  ).toThrow()
})
it('rejects oversized or malformed data at the transport boundary', () => {
  expect(() => decodeBenchFrame(' '.repeat(4_194_305), 'p', 's')).toThrow()
  const bad = structuredClone(frame)
  bad.devices[0].signals[0].points[0].timestamp = 'invalid'
  expect(() => decodeBenchFrame(JSON.stringify(bad), 'p', 's')).toThrow()
})

class FakeSocket {
  static all: FakeSocket[] = []
  onopen: (() => void) | null = null
  onmessage: ((event: { data: string }) => void) | null = null
  onerror: (() => void) | null = null
  onclose: ((event: { code: number }) => void) | null = null
  send = vi.fn()
  close = vi.fn(() => this.onclose?.({ code: 1006 }))
  constructor(readonly url: string) {
    FakeSocket.all.push(this)
  }
}
it('authenticates first, accepts heartbeats without samples, and cleans up retries', () => {
  vi.useFakeTimers()
  vi.stubGlobal('WebSocket', FakeSocket)
  FakeSocket.all = []
  const receive = vi.fn(),
    unavailable = vi.fn()
  try {
    const stop = connectBenchStream({
      baseUrl: 'http://localhost:8000/api/v1',
      project: 'p',
      session: 's',
      token: 'fixture-token',
      receive,
      unavailable
    })
    const socket = FakeSocket.all[0]
    socket.onopen?.()
    expect(socket.send).toHaveBeenCalledExactlyOnceWith(
      JSON.stringify({ type: 'authenticate', token: 'fixture-token', project_id: 'p' })
    )
    for (let i = 0; i < 5; i++) {
      vi.advanceTimersByTime(5000)
      socket.onmessage?.({
        data: JSON.stringify({ type: 'heartbeat', project_id: 'p', session_id: 's' })
      })
    }
    expect(receive).not.toHaveBeenCalled()
    expect(socket.close).not.toHaveBeenCalled()
    socket.onmessage?.({ data: JSON.stringify(frame) })
    expect(receive).toHaveBeenCalledOnce()
    socket.onclose?.({ code: 1006 })
    vi.advanceTimersByTime(1000)
    expect(FakeSocket.all).toHaveLength(2)
    stop()
    vi.advanceTimersByTime(60_000)
    expect(FakeSocket.all).toHaveLength(2)
  } finally {
    vi.unstubAllGlobals()
    vi.useRealTimers()
  }
})
it('fails closed on revoked access without reconnecting', () => {
  vi.useFakeTimers()
  vi.stubGlobal('WebSocket', FakeSocket)
  FakeSocket.all = []
  const unavailable = vi.fn()
  try {
    const stop = connectBenchStream({
      baseUrl: 'http://localhost:8000/api/v1',
      project: 'p',
      session: 's',
      token: 'fixture-token',
      receive: vi.fn(),
      unavailable
    })
    FakeSocket.all[0].onclose?.({ code: 4403 })
    expect(unavailable).toHaveBeenLastCalledWith(true)
    vi.advanceTimersByTime(60_000)
    expect(FakeSocket.all).toHaveLength(1)
    stop()
  } finally {
    vi.unstubAllGlobals()
    vi.useRealTimers()
  }
})

it('decodes a channel display and display range and refuses malformed ones', () => {
  const labelled = structuredClone(frame) as unknown as {
    devices: { signals: Record<string, unknown>[] }[]
  }
  Object.assign(labelled.devices[0].signals[0], {
    display: 'angle',
    range: { min: -90, max: 90 }
  })
  const [device] = decodeBenchFrame(JSON.stringify(labelled), 'p', 's')
  expect(device.signals[0].display).toBe('angle')
  expect(device.signals[0].range).toEqual({ min: -90, max: 90 })
  expect(decodeBenchFrame(JSON.stringify(frame), 'p', 's')[0].signals[0].range).toBeUndefined()
  // Decision d9: an unknown display decodes as absent (a plot); it no longer closes the socket.
  const unknown = structuredClone(frame) as unknown as {
    devices: { signals: Record<string, unknown>[] }[]
  }
  Object.assign(unknown.devices[0].signals[0], { display: 'sparkline' })
  const [plain] = decodeBenchFrame(JSON.stringify(unknown), 'p', 's')
  expect(plain.signals[0]).not.toHaveProperty('display')
  for (const bad of [{ range: { min: 2, max: 1 } }, { range: { min: 0 } }, { range: 'wide' }]) {
    const broken = structuredClone(frame) as unknown as {
      devices: { signals: Record<string, unknown>[] }[]
    }
    Object.assign(broken.devices[0].signals[0], bad)
    expect(() => decodeBenchFrame(JSON.stringify(broken), 'p', 's')).toThrow()
  }
})

const withStreamSocket = (
  check: (socket: FakeSocket, receive: () => void, unavailable: () => void) => void
): void => {
  vi.useFakeTimers()
  vi.stubGlobal('WebSocket', FakeSocket)
  FakeSocket.all = []
  const receive = vi.fn(),
    unavailable = vi.fn()
  try {
    const stop = connectBenchStream({
      baseUrl: 'http://localhost:8000/api/v1',
      project: 'p',
      session: 's',
      token: 'fixture-token',
      receive,
      unavailable
    })
    check(FakeSocket.all[0], receive, unavailable)
    stop()
  } finally {
    vi.unstubAllGlobals()
    vi.useRealTimers()
  }
}

const HEARTBEAT = JSON.stringify({ type: 'heartbeat', project_id: 'p', session_id: 's' })
/** The newest socket drops with `code`, and its reconnect (if one is due) fires. */
const drop = (code: number): void => {
  FakeSocket.all.at(-1)?.onclose?.({ code })
  vi.advanceTimersToNextTimer()
}

it('bounds reconnects to five failures in a row: a valid frame starts the count again', () => {
  withStreamSocket(() => {
    for (let cycle = 0; cycle < 6; cycle++) {
      drop(1006)
      FakeSocket.all.at(-1)?.onmessage?.({ data: HEARTBEAT })
    }
    expect(FakeSocket.all).toHaveLength(7)
    drop(1006)
    expect(FakeSocket.all).toHaveLength(8)
  })
})

it('stops after five failures in a row with no frame', () => {
  withStreamSocket(() => {
    for (let failure = 0; failure < 5; failure++) drop(1006)
    expect(FakeSocket.all).toHaveLength(6)
    drop(1006)
    expect(FakeSocket.all).toHaveLength(6)
  })
})

it('stops at once on a scope or policy close, and comes back after a normal close', () => {
  for (const code of [4400, 4401, 4403, 4404, 1008])
    withStreamSocket(() => {
      drop(code)
      expect(FakeSocket.all).toHaveLength(1)
    })
  withStreamSocket(() => {
    drop(1000)
    expect(FakeSocket.all).toHaveLength(2)
  })
})

it('counts code points in every string it caps: a signal of 128 emoji is kept', () => {
  const named = structuredClone(frame)
  named.devices[0].signals[0].signal = '\u{1F916}'.repeat(128)
  expect(decodeBenchFrame(JSON.stringify(named), 'p', 's')[0].signals[0].signal).toHaveLength(256)
  named.devices[0].signals[0].signal = '\u{1F916}'.repeat(129)
  expect(() => decodeBenchFrame(JSON.stringify(named), 'p', 's')).toThrow()
})

it('decodes the telemetry fixture as before', () => {
  const raw = streamFixture('telemetry.json')
  expect(benchFrameKind(raw, 'p', 's')).toBe('telemetry')
  const [device] = decodeBenchFrame(raw, 'p', 's')
  expect(device).toEqual({
    device_id: 'd',
    resolved_entity_id: 'entity',
    signals: [
      {
        signal: 'position',
        display_role: 'primary',
        display: 'angle',
        range: { min: -90, max: 90 },
        points: [{ timestamp: '2026-09-16T00:00:00Z', value: 1, unit: 'rad' }]
      }
    ]
  })
})

it('classifies frames: telemetry, heartbeat, and any other type as other', () => {
  const heartbeat = JSON.stringify({ type: 'heartbeat', project_id: 'p', session_id: 's' })
  expect(benchFrameKind(heartbeat, 'p', 's')).toBe('heartbeat')
  expect(isBenchHeartbeat(heartbeat, 'p', 's')).toBe(true)
  expect(benchFrameKind(streamFixture('unknown-type.json'), 'p', 's')).toBe('other')
  expect(isBenchHeartbeat(streamFixture('unknown-type.json'), 'p', 's')).toBe(false)
  expect(benchFrameKind(JSON.stringify({ project_id: 'p' }), 'p', 's')).toBe('other')
  expect(benchFrameKind(JSON.stringify({ type: 7 }), 'p', 's')).toBe('other')
  expect(() => benchFrameKind(heartbeat, 'other', 's')).toThrow()
  expect(() => benchFrameKind(streamFixture('telemetry.json'), 'p', 'other')).toThrow()
  expect(() => benchFrameKind('invalid', 'p', 's')).toThrow()
  expect(() => benchFrameKind('[1]', 'p', 's')).toThrow()
  expect(() => benchFrameKind('null', 'p', 's')).toThrow()
  expect(() => benchFrameKind(' '.repeat(4_194_305), 'p', 's')).toThrow()
  expect(() => benchFrameKind(42, 'p', 's')).toThrow()
})

it('ignores an unknown frame type on the socket and resets the watchdog', () => {
  withStreamSocket((socket, receive, unavailable) => {
    for (let i = 0; i < 5; i++) {
      vi.advanceTimersByTime(5000)
      socket.onmessage?.({ data: streamFixture('unknown-type.json') })
    }
    expect(receive).not.toHaveBeenCalled()
    expect(unavailable).not.toHaveBeenCalled()
    expect(socket.close).not.toHaveBeenCalled()
  })
})

it('still closes the socket 1008 on a frame that fails to decode', () => {
  withStreamSocket((socket, receive, unavailable) => {
    socket.onmessage?.({
      data: streamFixture('telemetry.json').replace('"value": 1', '"value": 1e999')
    })
    expect(receive).not.toHaveBeenCalled()
    expect(unavailable).toHaveBeenCalled()
    expect(socket.close).toHaveBeenCalledWith(1008, 'Invalid telemetry frame')
  })
})

it('ignores unknown keys on the frame, a device and a series', () => {
  const devices = decodeBenchFrame(streamFixture('links-and-replay.json'), 'p', 's')
  expect(devices).toEqual([
    {
      device_id: 'd',
      resolved_entity_id: null,
      signals: [
        {
          signal: 'position',
          display_role: undefined,
          points: [{ timestamp: '2026-09-16T00:00:00Z', value: 2, unit: null }]
        }
      ]
    }
  ])
  expect(devices[0]).not.toHaveProperty('brain_id')
  expect(devices[0].signals[0]).not.toHaveProperty('clock')
})

it('decodes an unknown display as absent and an unknown role as null', () => {
  const [shown] = decodeBenchFrame(streamFixture('unknown-display.json'), 'p', 's')
  expect(shown.signals[0]).not.toHaveProperty('display')
  expect(shown.signals[0].range).toEqual({ min: 0, max: 10 })
  const [roled] = decodeBenchFrame(streamFixture('unknown-role.json'), 'p', 's')
  expect(roled.signals[0].display_role).toBeNull()
})

it('still throws on non-finite values, a reversed range, duplicates, wrong scope and size', () => {
  const raw = streamFixture('telemetry.json')
  const parsed = JSON.parse(raw) as {
    devices: { signals: Record<string, unknown>[] }[]
  }
  const reversed = structuredClone(parsed)
  reversed.devices[0].signals[0].range = { min: 90, max: -90 }
  const duplicate = structuredClone(parsed)
  duplicate.devices[0].signals.push(duplicate.devices[0].signals[0])
  for (const bad of [
    raw.replace('"value": 1', '"value": 1e999'),
    raw.replace('"min": -90', '"min": -1e999'),
    JSON.stringify(reversed),
    JSON.stringify(duplicate)
  ])
    expect(() => decodeBenchFrame(bad, 'p', 's')).toThrow()
  expect(() => decodeBenchFrame(raw, 'other', 's')).toThrow()
  expect(() => decodeBenchFrame(raw + ' '.repeat(4_194_304), 'p', 's')).toThrow()
})
