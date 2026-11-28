// SOLUSDEV-330 P7-17: a session's looks and model calls as the bench reads them (spec 1.12,
// 1.17; live-bench.md Appendix C). The server's `SessionLooksOut` decodes strictly; an absent or
// null `looks` reads null; the model calls keep the known kinds as whole counts.
import { describe, expect, it } from 'vitest'
import { decodeModelCalls, decodeSessionLooks, lookingAt, type SessionLooks } from './benchLooks'

const CAMERA = '00000000-0000-4000-8000-000000000051'
const OTHER = '00000000-0000-4000-8000-000000000052'

/** The server's shape (spec 1.12, `SessionLooksOut`), as the wire carries it. */
const WIRE = {
  used: 3,
  cap: 40,
  cadence_s: 5,
  test_running: true,
  in_flight: CAMERA,
  watching: null,
  watching_until: null,
  last_at: '2026-11-22T10:00:00Z',
  note: 'turn'
}

const LOOKS: SessionLooks = {
  used: 3,
  cap: 40,
  cadenceS: 5,
  testRunning: true,
  inFlight: CAMERA,
  watching: null,
  watchingUntil: null,
  lastAt: '2026-11-22T10:00:00Z',
  note: 'turn'
}

describe('decodeSessionLooks', () => {
  it("decodes the server's shape", () => {
    expect(decodeSessionLooks(WIRE)).toEqual(LOOKS)
  })

  it('reads an absent or null looks as null', () => {
    expect(decodeSessionLooks(undefined)).toBeNull()
    expect(decodeSessionLooks(null)).toBeNull()
  })

  it('decodes a watch with its end and no note', () => {
    const raw = {
      ...WIRE,
      in_flight: null,
      watching: CAMERA,
      watching_until: '2026-11-22T10:01:00Z',
      note: null
    }
    expect(decodeSessionLooks(raw)).toMatchObject({
      inFlight: null,
      watching: CAMERA,
      watchingUntil: '2026-11-22T10:01:00Z',
      note: null
    })
  })

  it('decodes each of the six notes and a cadence of 0 or 60', () => {
    for (const note of ['cap_reached', 'budget', 'rate_limited', 'breaker', 'turn', 'no_picture'])
      expect(decodeSessionLooks({ ...WIRE, note })?.note).toBe(note)
    expect(decodeSessionLooks({ ...WIRE, cadence_s: 0 })?.cadenceS).toBe(0)
    expect(decodeSessionLooks({ ...WIRE, cadence_s: 60 })?.cadenceS).toBe(60)
  })

  it.each([
    ['an unknown key', { ...WIRE, extra: 1 }],
    ['used 41', { ...WIRE, used: 41 }],
    ['a negative used', { ...WIRE, used: -1 }],
    ['a fractional used', { ...WIRE, used: 1.5 }],
    ['a note outside the six words', { ...WIRE, note: 'tired' }],
    ['a non-uuid in_flight', { ...WIRE, in_flight: 'camera-1' }],
    ['a non-uuid watching', { ...WIRE, watching: '../x' }],
    ['a cadence of 3', { ...WIRE, cadence_s: 3 }],
    ['a cadence of 61', { ...WIRE, cadence_s: 61 }],
    ['a string test_running', { ...WIRE, test_running: 'yes' }],
    ['a bad last_at', { ...WIRE, last_at: 'yesterday' }],
    ['a missing used', { ...WIRE, used: undefined }],
    ['a list', [WIRE]],
    ['a string', 'looks']
  ])('throws on %s', (_name, raw) => {
    expect(() => decodeSessionLooks(raw)).toThrow()
  })
})

describe('decodeModelCalls', () => {
  it('reads an absent or null value as no calls', () => {
    expect(decodeModelCalls(undefined)).toEqual({})
    expect(decodeModelCalls(null)).toEqual({})
  })

  it('keeps the known kinds and drops any other', () => {
    const raw = { notice: 1, look: 3, watch: 9, narrator: 2, summary: 0, other: 5 }
    expect(decodeModelCalls(raw)).toEqual({ notice: 1, look: 3, watch: 9, narrator: 2, summary: 0 })
  })

  it.each([
    ['a negative count', { look: -1 }],
    ['a fraction', { look: 1.5 }],
    ['a string count', { look: '3' }],
    ['a list', [1, 2]],
    ['a number', 4]
  ])('throws on %s', (_name, raw) => {
    expect(() => decodeModelCalls(raw)).toThrow()
  })

  it('makes a new object (the raw value is not returned)', () => {
    const raw = { look: 2 }
    expect(decodeModelCalls(raw)).not.toBe(raw)
  })
})

describe('lookingAt', () => {
  const now = new Date('2026-11-22T10:00:30Z')
  const watch: SessionLooks = {
    ...LOOKS,
    inFlight: null,
    watching: CAMERA,
    watchingUntil: '2026-11-22T10:01:00Z'
  }

  it('answers look while a look reads the camera', () => {
    expect(lookingAt(LOOKS, CAMERA, now)).toBe('look')
  })

  it('answers watch while a watch reads the camera before its end', () => {
    expect(lookingAt(watch, CAMERA, now)).toBe('watch')
  })

  it('answers null after the watch ended, and for a watch with no end', () => {
    expect(lookingAt(watch, CAMERA, new Date('2026-11-22T10:01:00Z'))).toBeNull()
    expect(lookingAt({ ...watch, watchingUntil: null }, CAMERA, now)).toBeNull()
  })

  it('answers null for another camera, for no looks and for a session not looking', () => {
    expect(lookingAt(LOOKS, OTHER, now)).toBeNull()
    expect(lookingAt(watch, OTHER, now)).toBeNull()
    expect(lookingAt(null, CAMERA, now)).toBeNull()
    expect(lookingAt({ ...LOOKS, inFlight: null }, CAMERA, now)).toBeNull()
  })

  it('a watch wins over a look of the same camera', () => {
    expect(lookingAt({ ...watch, inFlight: CAMERA }, CAMERA, now)).toBe('watch')
  })
})
