// SOLUSDEV-330 P7-18: a look finding's note and stills (spec 1.11, 1.17; bench-sessions.md §16.7).
// The note decodes strictly; a 404 (a camera hidden from the viewer) reads null; a still is
// fetched with the bearer and a refusal envelope rejects.
import { describe, expect, it, vi } from 'vitest'
import type { ApiClient } from '../../../lib/api/client'
import { ApiError } from '../../../lib/api/envelope.types'
import { decodeLookNote, fetchLookStill, getLookNote, withoutLookIds } from './lookApi'

const FINDING = '0b7e4c1a-2d3f-4a5b-8c6d-7e8f9a0b1c2d'
const LOOK = '1c8f5d2b-3e4a-4b6c-9d7e-8f9a0b1c2d3e'
const CAMERA = '2d9a6e3c-4f5b-4c7d-8e8f-9a0b1c2d3e4f'
const STILL = '3e0b7f4d-5a6c-4d8e-9f9a-0b1c2d3e4f5a'

const still = (over: Record<string, unknown> = {}): Record<string, unknown> => ({
  artifact_id: STILL,
  at: '2026-11-22T10:00:05.250000Z',
  width: 640,
  height: 360,
  ...over
})

/** The server's `LookNoteOut`, as the route answers it. */
const wire = (over: Record<string, unknown> = {}): Record<string, unknown> => ({
  finding_id: FINDING,
  look_id: LOOK,
  camera_id: CAMERA,
  trigger: 'finding',
  at: '2026-11-22T10:00:05.250000Z',
  sees: 'The gripper is open and the cube sits left of it.',
  what: 'Check the gripper servo.',
  stills: [still()],
  ...over
})

const fakeClient = (request: ApiClient['request']): ApiClient => ({
  request,
  requestPage: vi.fn()
})

describe('decodeLookNote', () => {
  it('decodes the server shape', () => {
    expect(decodeLookNote(wire())).toEqual({
      findingId: FINDING,
      lookId: LOOK,
      cameraId: CAMERA,
      trigger: 'finding',
      at: '2026-11-22T10:00:05.250000Z',
      sees: 'The gripper is open and the cube sits left of it.',
      what: 'Check the gripper servo.',
      stills: [{ artifactId: STILL, at: '2026-11-22T10:00:05.250000Z', width: 640, height: 360 }]
    })
  })

  it('reads an absent or null `what` as null and no stills as none', () => {
    const noWhat = Object.fromEntries(
      Object.entries(wire({ stills: [] })).filter(([key]) => key !== 'what')
    )
    expect(decodeLookNote(noWhat)).toMatchObject({ what: null, stills: [] })
    expect(decodeLookNote(wire({ what: null })).what).toBeNull()
  })

  it('refuses an unknown key', () => {
    expect(() => decodeLookNote(wire({ explanation: 'x' }))).toThrow()
    expect(() => decodeLookNote(wire({ stills: [still({ url: 'https://x' })] }))).toThrow()
  })

  it('refuses 4 stills', () => {
    expect(() => decodeLookNote(wire({ stills: [still(), still(), still(), still()] }))).toThrow()
  })

  it('refuses a 401-character `sees` and keeps a 400-character one', () => {
    expect(() => decodeLookNote(wire({ sees: 'a'.repeat(401) }))).toThrow()
    expect(decodeLookNote(wire({ sees: 'a'.repeat(400) })).sees).toHaveLength(400)
    expect(() => decodeLookNote(wire({ what: 'a'.repeat(201) }))).toThrow()
  })

  it('refuses an unknown trigger, a bad id, a still past 640 x 360 and a non-record', () => {
    expect(() => decodeLookNote(wire({ trigger: 'scheduled' }))).toThrow()
    expect(() => decodeLookNote(wire({ look_id: 'look-1' }))).toThrow()
    expect(() => decodeLookNote(wire({ stills: [still({ width: 641 })] }))).toThrow()
    expect(() => decodeLookNote(wire({ stills: [still({ height: 0 })] }))).toThrow()
    expect(() => decodeLookNote(null)).toThrow()
    expect(() => decodeLookNote([wire()])).toThrow()
  })
})

describe('withoutLookIds', () => {
  const evidence = {
    look_id: 'l1',
    camera_id: 'c1',
    still_ids: ['a1'],
    note_id: 'n1',
    trigger: 'x'
  }

  it("leaves a look finding's id keys out, in a new object", () => {
    const out = withoutLookIds({ rule_id: 'sol_look', evidence })
    expect(out).toEqual({ trigger: 'x' })
    expect(evidence).toHaveProperty('look_id', 'l1')
  })

  it("keeps any other finding's evidence as it is", () => {
    expect(withoutLookIds({ rule_id: 'sensor_frozen', evidence })).toBe(evidence)
  })
})

describe('getLookNote', () => {
  it('reads the note through the typed client', async () => {
    const request = vi.fn().mockResolvedValue(wire())
    const note = await getLookNote('p1', FINDING, fakeClient(request))
    expect(request).toHaveBeenCalledExactlyOnceWith(`/projects/p1/bench/looks/${FINDING}`)
    expect(note?.lookId).toBe(LOOK)
  })

  it('answers null on 404', async () => {
    const request = vi.fn().mockRejectedValue(new ApiError(404, 'not_found', 'Look not found'))
    await expect(getLookNote('p1', FINDING, fakeClient(request))).resolves.toBeNull()
  })

  it('rejects any other refusal and a note that does not decode', async () => {
    const refused = vi.fn().mockRejectedValue(new ApiError(403, 'forbidden', 'No'))
    await expect(getLookNote('p1', FINDING, fakeClient(refused))).rejects.toThrow('No')
    const bad = vi.fn().mockResolvedValue(wire({ stills: 'all' }))
    await expect(getLookNote('p1', FINDING, fakeClient(bad))).rejects.toThrow()
  })
})

describe('fetchLookStill', () => {
  const bytes = new Uint8Array([0xff, 0xd8, 0xff, 0xd9])

  it('sends the bearer to the still path and answers the bytes', async () => {
    const fetchSpy = vi.fn().mockResolvedValue(new Response(bytes, { status: 200 }))
    const out = await fetchLookStill('p1', FINDING, STILL, {
      fetch: fetchSpy,
      getToken: () => Promise.resolve('tok'),
      baseUrl: 'http://api.test/api/v1'
    })
    expect(fetchSpy).toHaveBeenCalledExactlyOnceWith(
      `http://api.test/api/v1/projects/p1/bench/looks/${FINDING}/stills/${STILL}`,
      { headers: { Authorization: 'Bearer tok' } }
    )
    expect(new Uint8Array(out)).toEqual(bytes)
  })

  it('sends no Authorization header without a token', async () => {
    const fetchSpy = vi.fn().mockResolvedValue(new Response(bytes, { status: 200 }))
    await fetchLookStill('p1', FINDING, STILL, {
      fetch: fetchSpy,
      getToken: () => Promise.resolve(null),
      baseUrl: 'http://api.test/api/v1'
    })
    expect(fetchSpy.mock.calls[0]?.[1]).toEqual({ headers: {} })
  })

  it('rejects a refusal envelope', async () => {
    const envelope = { error: { code: 'not_found', message: 'Look not found' } }
    const fetchSpy = vi
      .fn()
      .mockResolvedValue(new Response(JSON.stringify(envelope), { status: 404 }))
    const read = fetchLookStill('p1', FINDING, STILL, {
      fetch: fetchSpy,
      getToken: () => Promise.resolve('tok'),
      baseUrl: 'http://api.test/api/v1'
    })
    await expect(read).rejects.toMatchObject({ status: 404, code: 'not_found' })
  })

  it('rejects a refusal whose body is not JSON', async () => {
    const fetchSpy = vi.fn().mockResolvedValue(new Response('<html>', { status: 502 }))
    const read = fetchLookStill('p1', FINDING, STILL, {
      fetch: fetchSpy,
      getToken: () => Promise.resolve(null),
      baseUrl: 'http://api.test/api/v1'
    })
    await expect(read).rejects.toMatchObject({ status: 502 })
  })
})
