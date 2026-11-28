// SOLUSDEV-330 P6-24: a recorded lidar's scans (spec 1.15 "The scans route", 1.11 the stored
// layouts, 1.19). The read is the frames route's, at `/scans`: the bearer, the path joined to the
// API base, the abort signal, an error body unwrapped. The SSC1 body is untrusted: a wrong magic, a
// length past the body, a message whose own count disagrees with its length, 513 scans, 65,537
// points or a body over 4 MiB refuse it whole.
import { describe, expect, it, vi, type Mock } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import { decodeScanBody, fetchRecordedScans } from './recordedScans'

const BASE = 'https://api.example.invalid/api/v1'
const MIB = 1024 * 1024
const T0_US = 1_763_560_000_000_000

/** A polar message (1.11): angle_min, angle_increment, count, ranges; little-endian. */
function polar(angleMin: number, step: number, ranges: readonly number[]): Uint8Array {
  const out = new Uint8Array(12 + 4 * ranges.length)
  const view = new DataView(out.buffer)
  view.setFloat32(0, angleMin, true)
  view.setFloat32(4, step, true)
  view.setUint32(8, ranges.length, true)
  ranges.forEach((r, i) => view.setFloat32(12 + 4 * i, r, true))
  return out
}

/** A points message (1.11): count, then x y z for each point; little-endian. */
function points(xyz: readonly number[]): Uint8Array {
  const out = new Uint8Array(4 + 4 * xyz.length)
  const view = new DataView(out.buffer)
  view.setUint32(0, xyz.length / 3, true)
  xyz.forEach((v, i) => view.setFloat32(4 + 4 * i, v, true))
  return out
}

/** An SSC1 body as the route writes it: per scan a length, its capture time, its message. */
function body(kind: 1 | 2, messages: readonly Uint8Array[], truncated = false): ArrayBuffer {
  const size = 8 + messages.reduce((n, m) => n + 12 + m.length, 0)
  const out = new Uint8Array(size)
  const view = new DataView(out.buffer)
  out.set([0x53, 0x53, 0x43, 0x31, truncated ? 1 : 0, kind, 0, 0])
  let at = 8
  messages.forEach((message, i) => {
    view.setUint32(at, 8 + message.length)
    view.setBigInt64(at + 4, BigInt(T0_US + i * 100_000))
    out.set(message, at + 12)
    at += 12 + message.length
  })
  return out.buffer
}

const okFetch = (bytes: ArrayBuffer = body(1, [])): Mock<() => Promise<Response>> =>
  vi.fn(async () => new Response(bytes, { status: 200 }))

describe('fetchRecordedScans', () => {
  it('asks the scans route of the run’s sensor with from_ms and to_ms, and the bearer', async () => {
    const fetchImpl = okFetch()
    const abort = new AbortController()
    await fetchRecordedScans(
      'p 1',
      'run/1',
      'a1',
      { fromMs: 5000.4, toMs: 7000 },
      { fetchImpl, baseUrl: BASE, getToken: async () => 'tok', signal: abort.signal }
    )

    const [url, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit]
    expect(url).toBe(
      `${BASE}/projects/p%201/bench/runs/run%2F1/sensors/a1/scans?from_ms=5000&to_ms=7000`
    )
    expect(init.headers).toEqual({ Authorization: 'Bearer tok' })
    expect(init.signal).toBe(abort.signal)
  })

  it('asks from_ms alone for the one scan at or before, never below 0', async () => {
    const fetchImpl = okFetch()
    await fetchRecordedScans('p1', 'r1', 'a1', { fromMs: -3 }, { fetchImpl, baseUrl: BASE })
    expect(fetchImpl.mock.calls[0][0 as never]).toBe(
      `${BASE}/projects/p1/bench/runs/r1/sensors/a1/scans?from_ms=0`
    )
  })

  it('unwraps an error body into the envelope’s error', async () => {
    const error = { ok: false, data: null, error: { code: 'not_found', message: 'Not found' } }
    const fetchImpl = vi.fn(async () => new Response(JSON.stringify(error), { status: 404 }))
    const read = fetchRecordedScans('p1', 'r1', 'a1', { fromMs: 0 }, { fetchImpl, baseUrl: BASE })
    await expect(read).rejects.toBeInstanceOf(ApiError)
  })
})

describe('decodeScanBody', () => {
  it('reads polar scans: angles from angle_min by the step, ranges with NaN kept', () => {
    const read = decodeScanBody(body(1, [polar(-1, 0.5, [1, Number.NaN, 2]), polar(0, 1, [4])]))

    expect(read.truncated).toBe(false)
    expect(read.kind).toBe('scan')
    expect(read.scans).toHaveLength(2)
    const [first, second] = read.scans
    if (first.kind !== 'scan' || second.kind !== 'scan') throw new Error('not polar')
    expect([...first.angles]).toEqual([-1, -0.5, 0])
    expect(first.ranges[0]).toBe(1)
    expect(Number.isNaN(first.ranges[1])).toBe(true)
    expect(first.at).toBe(T0_US / 1000)
    expect(second.at).toBe(T0_US / 1000 + 100)
  })

  it('reads points scans and the truncated flag', () => {
    const read = decodeScanBody(body(2, [points([1, 2, 3, 4, 5, 6])], true))

    expect(read.truncated).toBe(true)
    expect(read.kind).toBe('points')
    const [cloud] = read.scans
    if (cloud.kind !== 'points') throw new Error('not points')
    expect([...cloud.xyz]).toEqual([1, 2, 3, 4, 5, 6])
  })

  it('reads an empty body', () => {
    expect(decodeScanBody(body(1, []))).toEqual({ truncated: false, kind: 'scan', scans: [] })
  })
})

describe('decodeScanBody: refusals', () => {
  it('refuses a wrong magic, a short header, an unknown kind and set reserved bytes', () => {
    const wrong = new Uint8Array(body(1, [polar(0, 1, [1])]))
    wrong[3] = 0x32
    expect(() => decodeScanBody(wrong.buffer)).toThrow()
    expect(() => decodeScanBody(new ArrayBuffer(5))).toThrow()
    const kind = new Uint8Array(body(1, []))
    kind[5] = 3
    expect(() => decodeScanBody(kind.buffer)).toThrow()
    const reserved = new Uint8Array(body(1, []))
    reserved[7] = 1
    expect(() => decodeScanBody(reserved.buffer)).toThrow()
  })

  it('refuses a length past the body and one shorter than a capture time', () => {
    const past = new Uint8Array(body(1, [polar(0, 1, [1])]))
    new DataView(past.buffer).setUint32(8, 8 + 16 + 1)
    expect(() => decodeScanBody(past.buffer)).toThrow()
    const short = new Uint8Array(body(1, [polar(0, 1, [1])]))
    new DataView(short.buffer).setUint32(8, 7)
    expect(() => decodeScanBody(short.buffer)).toThrow()
  })

  it('refuses a message whose count disagrees with its length, and a points scan in a polar body', () => {
    const lying = polar(0, 1, [1, 2])
    new DataView(lying.buffer).setUint32(8, 3, true)
    expect(() => decodeScanBody(body(1, [lying]))).toThrow()
    expect(() => decodeScanBody(body(1, [points([1, 2, 3])]))).toThrow()
  })

  it('refuses a capture time out of range', () => {
    const late = new Uint8Array(body(1, [polar(0, 1, [1])]))
    new DataView(late.buffer).setBigInt64(12, 2n ** 60n)
    expect(() => decodeScanBody(late.buffer)).toThrow()
  })

  it('reads 512 scans and refuses 513', () => {
    const one = polar(0, 1, [1])
    expect(
      decodeScanBody(
        body(
          1,
          Array.from({ length: 512 }, () => one)
        )
      ).scans
    ).toHaveLength(512)
    expect(() =>
      decodeScanBody(
        body(
          1,
          Array.from({ length: 513 }, () => one)
        )
      )
    ).toThrow()
  })

  it('reads 65,536 points a scan and refuses 65,537', () => {
    const fits = new Array<number>(65_536).fill(1)
    expect(decodeScanBody(body(1, [polar(0, 0.001, fits)])).scans).toHaveLength(1)
    const over = new Array<number>(65_537).fill(1)
    expect(() => decodeScanBody(body(1, [polar(0, 0.001, over)]))).toThrow()
    expect(() => decodeScanBody(body(2, [points(new Array<number>(3 * 65_537).fill(0))]))).toThrow()
  })

  it('refuses a body over 4 MiB + 8', () => {
    // 16 scans of 65,530 ranges: 16 x (12 + 12 + 4 x 65,530) bytes = exactly 4 MiB after the header.
    const scan = polar(0, 0.001, new Array<number>(65_530).fill(1))
    const sixteen = Array.from({ length: 16 }, () => scan)
    const fits = body(1, sixteen)
    expect(fits.byteLength).toBe(4 * MIB + 8)
    expect(decodeScanBody(fits).scans).toHaveLength(16)
    expect(() => decodeScanBody(body(1, [...sixteen, polar(0, 1, [])]))).toThrow(/too large/)
  })
})
