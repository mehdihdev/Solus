// SOLUSDEV-330 P5-16: a recorded camera's units (spec 1.15; the frames route, 1.9; the body, 1.5).
// The read is built like `fetchRunFile`: the bearer, the path joined to the API base, the abort
// signal from the transport, an error body unwrapped. Times count from `summary.started_at`, so a
// run whose sample starts before it still asks the playhead as it is. The body is refused whole
// when its magic, a length, its unit count or its size is wrong.
import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import type { RunDetail } from '../runs/runsApi'
import { originLeadMs } from '../sessions/recordedSessionModel'
import type { RunFileTransport } from '../sessions/runFiles'
import { decodeFrameBody, fetchRecordedFrames, type RecordedUnit } from './recordedFrames'

const BASE = 'https://api.example.invalid/api/v1'
const MIB = 1024 * 1024

function okFetch(body: ArrayBuffer = new ArrayBuffer(8)): ReturnType<typeof vi.fn> {
  return vi.fn(async () => new Response(body, { status: 200 }))
}

/** A frames body as the server writes it (1.5 `frames_body`; P6 1.15: the codec byte). */
function body(units: readonly RecordedUnit[], truncated = false, codec = 0): ArrayBuffer {
  const size = 8 + units.reduce((n, u) => n + 13 + u.data.length, 0)
  const out = new Uint8Array(size)
  const view = new DataView(out.buffer)
  out.set([0x53, 0x56, 0x55, 0x31, truncated ? 1 : 0, codec, 0, 0])
  let at = 8
  for (const unit of units) {
    view.setUint32(at, 9 + unit.data.length)
    out[at + 4] = unit.key ? 1 : 0
    view.setBigInt64(at + 5, BigInt(unit.captureUs))
    out.set(unit.data, at + 13)
    at += 13 + unit.data.length
  }
  return out.buffer
}

const KEY: RecordedUnit = {
  key: true,
  captureUs: 1_763_560_000_000_000,
  data: new Uint8Array([0, 0, 0, 1, 0x65, 9])
}
const DELTA: RecordedUnit = {
  key: false,
  captureUs: 1_763_560_000_066_666,
  data: new Uint8Array([0, 0, 1, 0x41, 7])
}

const transport = (
  fetchImpl: ReturnType<typeof vi.fn>,
  token: string | null = null
): RunFileTransport => ({
  fetchImpl,
  baseUrl: BASE,
  getToken: async () => token
})

describe('fetchRecordedFrames', () => {
  it('asks the frames route of the run’s sensor with from_ms and to_ms', async () => {
    const fetchImpl = okFetch(body([KEY]))
    const bytes = await fetchRecordedFrames(
      'p 1',
      'run/1',
      'a1',
      { fromMs: 5000, toMs: 7000 },
      {
        ...transport(fetchImpl)
      }
    )

    expect(fetchImpl).toHaveBeenCalledTimes(1)
    expect(fetchImpl.mock.calls[0][0]).toBe(
      `${BASE}/projects/p%201/bench/runs/run%2F1/sensors/a1/frames?from_ms=5000&to_ms=7000`
    )
    expect(decodeFrameBody(bytes).units).toHaveLength(1)
  })

  it('asks from_ms alone for one key unit, in whole ms and never below 0', async () => {
    const fetchImpl = okFetch()
    await fetchRecordedFrames('p1', 'r1', 'a1', { fromMs: 1234.6 }, transport(fetchImpl))
    await fetchRecordedFrames('p1', 'r1', 'a1', { fromMs: -40 }, transport(fetchImpl))

    expect(fetchImpl.mock.calls[0][0]).toBe(
      `${BASE}/projects/p1/bench/runs/r1/sensors/a1/frames?from_ms=1235`
    )
    expect(fetchImpl.mock.calls[1][0]).toBe(
      `${BASE}/projects/p1/bench/runs/r1/sensors/a1/frames?from_ms=0`
    )
  })

  it('asks the playhead as it is for a run whose sample starts 3 s before started_at', async () => {
    const detail = {
      summary: { started_at: '2026-11-19T14:05:03.000Z', ended_at: null },
      manifest: {
        started_at: '2026-11-19T14:05:03.000Z',
        packets: [{ timestamp: '2026-11-19T14:05:00.000Z', device_id: 'd', values: {}, units: {} }],
        segments: [],
        overview: []
      }
    } as unknown as RunDetail
    expect(originLeadMs(detail)).toBe(3000)
    const fetchImpl = okFetch()
    await fetchRecordedFrames(
      'p1',
      'r1',
      'a1',
      { fromMs: 8000, toMs: 10_000 },
      transport(fetchImpl)
    )

    expect(fetchImpl.mock.calls[0][0]).toContain('from_ms=8000&to_ms=10000')
  })
})

describe('fetchRecordedFrames: the transport', () => {
  it('passes the abort signal from the transport and sends the bearer token', async () => {
    const fetchImpl = okFetch()
    const controller = new AbortController()
    await fetchRecordedFrames(
      'p1',
      'r1',
      'a1',
      { fromMs: 0 },
      {
        ...transport(fetchImpl, 'tok'),
        signal: controller.signal
      }
    )
    const without = okFetch()
    await fetchRecordedFrames('p1', 'r1', 'a1', { fromMs: 0 }, transport(without))

    expect(fetchImpl.mock.calls[0][1]).toMatchObject({
      signal: controller.signal,
      headers: { Authorization: 'Bearer tok' }
    })
    expect(without.mock.calls[0][1]).toMatchObject({ headers: {} })
  })

  it('unwraps an error body into the envelope’s error', async () => {
    const error = JSON.stringify({ error: { code: 'not_found', message: 'Not found.' } })
    const fetchImpl = vi.fn(async () => new Response(error, { status: 404 }))
    const read = fetchRecordedFrames('p1', 'r1', 'a1', { fromMs: 0 }, transport(fetchImpl))

    await expect(read).rejects.toBeInstanceOf(ApiError)
    await expect(read).rejects.toMatchObject({ status: 404, code: 'not_found' })
  })
})

describe('decodeFrameBody', () => {
  it('reads the units in order with their key flag, capture time and bytes', () => {
    const read = decodeFrameBody(body([KEY, DELTA]))

    expect(read.truncated).toBe(false)
    expect(read.codec).toBe('h264')
    expect(read.units).toEqual([
      { ...KEY, codec: 'h264' },
      { ...DELTA, codec: 'h264' }
    ])
  })

  it('reads the truncated flag and an empty body', () => {
    expect(decodeFrameBody(body([KEY], true)).truncated).toBe(true)
    expect(decodeFrameBody(body([]))).toEqual({ truncated: false, codec: 'h264', units: [] })
  })

  // P6 1.15: the first reserved byte is the codec; any other value refuses the body.
  it('reads codec byte 0 as H.264, 1 as JPEG and 2 as PNG, on the body and on each unit', () => {
    const picture: RecordedUnit = { key: true, captureUs: 1, data: new Uint8Array([0xff, 0xd8]) }
    const cases = [
      [0, 'h264'],
      [1, 'jpeg'],
      [2, 'png']
    ] as const
    for (const [byte, codec] of cases) {
      const read = decodeFrameBody(body([picture], false, byte))
      expect(read.codec).toBe(codec)
      expect(read.units).toEqual([{ ...picture, codec }])
    }
  })

  it('refuses codec byte 3 and above, and a non-zero second or third reserved byte', () => {
    expect(() => decodeFrameBody(body([KEY], false, 3))).toThrow()
    expect(() => decodeFrameBody(body([KEY], false, 255))).toThrow()
    for (const at of [6, 7]) {
      const odd = new Uint8Array(body([KEY]))
      odd[at] = 1
      expect(() => decodeFrameBody(odd.buffer)).toThrow()
    }
  })

  it('refuses a wrong magic and a body shorter than its header', () => {
    const wrong = new Uint8Array(body([KEY]))
    wrong[3] = 0x32
    expect(() => decodeFrameBody(wrong.buffer)).toThrow()
    expect(() => decodeFrameBody(new ArrayBuffer(5))).toThrow()
  })

  it('refuses a length past the body and one shorter than a unit header', () => {
    const past = new Uint8Array(body([KEY]))
    new DataView(past.buffer).setUint32(8, 9 + KEY.data.length + 1)
    expect(() => decodeFrameBody(past.buffer)).toThrow()
    const short = new Uint8Array(body([KEY]))
    new DataView(short.buffer).setUint32(8, 8)
    expect(() => decodeFrameBody(short.buffer)).toThrow()
  })

  it('refuses a capture time past the safe integers', () => {
    const late = new Uint8Array(body([KEY]))
    new DataView(late.buffer).setBigInt64(13, 2n ** 60n)
    expect(() => decodeFrameBody(late.buffer)).toThrow()
  })

  it('reads 4,096 units and refuses 4,097', () => {
    const unit: RecordedUnit = { key: true, captureUs: 1, data: new Uint8Array([0, 0, 1, 0x65, 1]) }
    expect(decodeFrameBody(body(Array.from({ length: 4096 }, () => unit))).units).toHaveLength(4096)
    expect(() => decodeFrameBody(body(Array.from({ length: 4097 }, () => unit)))).toThrow()
  })

  it('refuses a body over 4 MiB + 8', () => {
    const big: RecordedUnit = { key: true, captureUs: 1, data: new Uint8Array(4 * MIB - 13 + 1) }
    expect(() => decodeFrameBody(body([big]))).toThrow()
    const fits: RecordedUnit = { key: true, captureUs: 1, data: new Uint8Array(4 * MIB - 13) }
    expect(decodeFrameBody(body([fits])).units).toHaveLength(1)
  })
})
