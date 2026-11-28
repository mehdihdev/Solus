// SOLUSDEV-330 P5-04: the stream rows of a session (1.1, 1.12) and the person's own camera
// sessions (`cameraSessionsOf`, and P5B-07's `recordingSessionsOf`).
import { describe, expect, it } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import {
  cameraSessionsOf,
  decodeSessionStreams,
  recordingSessionsOf,
  sessionStreamsOf
} from './benchStreams'

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`

const liveRow = (extra: Record<string, unknown> = {}): Record<string, unknown> => ({
  stream_id: uuid(1),
  part_id: uuid(2),
  device_id: 'bench_cam',
  kind: 'video',
  codec: 'avc1.42E01F',
  width: 640,
  height: 360,
  fps: 15,
  clock: { basis: 'wall', stamped_by: 'host' },
  producer: 'this-computer',
  status: 'live',
  started_at: '2026-11-21T10:00:00Z',
  ended_at: null,
  end_reason: null,
  units: 0,
  bytes: 0,
  ...extra
})
const endedRow = (extra: Record<string, unknown> = {}): Record<string, unknown> =>
  liveRow({
    stream_id: uuid(3),
    status: 'ended',
    ended_at: '2026-11-21T10:05:00Z',
    end_reason: 'session_ended',
    units: 4500,
    bytes: 2_000_000,
    ...extra
  })

const session = (extra: Partial<BenchSession> = {}): BenchSession => ({
  id: uuid(100),
  mode: 'real',
  provider: 'local_media',
  status: 'active',
  link: 'streaming',
  label: 'bench cam',
  created_at: '2026-11-21T10:00:00Z',
  ended_at: null,
  device: null,
  device_ids: [],
  counts: { ingested: 0, unresolved: 0 },
  last_summary: null,
  mine: true,
  subject: { kind: 'parts', root_id: uuid(2), name: 'bench cam', part_ids: [uuid(2)] },
  ...extra
})

describe('decodeSessionStreams', () => {
  it('decodes two rows and drops clock and producer', () => {
    const rows = decodeSessionStreams(session({ streams: [liveRow(), endedRow()] }))

    expect(rows).toHaveLength(2)
    expect(rows[0]).toEqual({
      stream_id: uuid(1),
      part_id: uuid(2),
      device_id: 'bench_cam',
      kind: 'video',
      codec: 'avc1.42E01F',
      width: 640,
      height: 360,
      fps: 15,
      status: 'live',
      started_at: '2026-11-21T10:00:00Z',
      ended_at: null,
      end_reason: null,
      units: 0,
      bytes: 0
    })
    expect(rows[0]).not.toHaveProperty('clock')
    expect(rows[0]).not.toHaveProperty('producer')
    expect(rows[1]).toMatchObject({ status: 'ended', end_reason: 'session_ended', units: 4500 })
  })

  it('reads a row with no size and no rate', () => {
    const rows = decodeSessionStreams(
      session({ streams: [liveRow({ width: null, height: null, fps: null })] })
    )

    expect(rows[0]).toMatchObject({ width: null, height: null, fps: null })
  })

  it('answers an empty list when the streams are absent or empty', () => {
    expect(decodeSessionStreams(session())).toEqual([])
    expect(decodeSessionStreams(session({ streams: [] }))).toEqual([])
  })

  it('takes 32 rows and refuses 33', () => {
    const many = (n: number): unknown[] => Array.from({ length: n }, () => liveRow())

    expect(decodeSessionStreams(session({ streams: many(32) }))).toHaveLength(32)
    expect(() => decodeSessionStreams(session({ streams: many(33) }))).toThrow()
  })

  it('refuses an unknown key, an unknown kind and a negative units', () => {
    for (const bad of [
      liveRow({ extra: 1 }),
      liveRow({ kind: 'thermal' }),
      liveRow({ units: -1 }),
      liveRow({ bytes: -1 })
    ])
      expect(() => decodeSessionStreams(session({ streams: [bad] }))).toThrow()
  })

  it('refuses a row that is not an object, a bad status and a bad end reason', () => {
    for (const bad of [
      'row',
      null,
      liveRow({ status: 'paused' }),
      endedRow({ end_reason: 'unplugged' }),
      liveRow({ stream_id: 'not-a-uuid' }),
      liveRow({ started_at: 'earlier' })
    ])
      expect(() => decodeSessionStreams(session({ streams: [bad] }))).toThrow()
  })
})

describe('decodeSessionStreams, ends and limits', () => {
  it('refuses an ended row without its end and a live row with one', () => {
    for (const bad of [
      endedRow({ ended_at: null }),
      endedRow({ end_reason: null }),
      liveRow({ ended_at: '2026-11-21T10:05:00Z' }),
      liveRow({ end_reason: 'closed' })
    ])
      expect(() => decodeSessionStreams(session({ streams: [bad] }))).toThrow(
        'Invalid session stream row.'
      )
  })

  it('takes the largest size and rate and refuses one past them', () => {
    const rows = decodeSessionStreams(
      session({ streams: [liveRow({ width: 1280, height: 720, fps: 60 })] })
    )

    expect(rows[0]).toMatchObject({ width: 1280, height: 720, fps: 60 })
    for (const bad of [
      liveRow({ width: 1281 }),
      liveRow({ height: 721 }),
      liveRow({ width: 0 }),
      liveRow({ height: 0 }),
      liveRow({ fps: 0 }),
      liveRow({ fps: 61 })
    ])
      expect(() => decodeSessionStreams(session({ streams: [bad] }))).toThrow()
  })

  it('refuses one bad row among good ones', () => {
    expect(() =>
      decodeSessionStreams(session({ streams: [liveRow(), liveRow({ units: 1.5 })] }))
    ).toThrow()
  })
})

describe('the stream rows of a robot computer (P10-22)', () => {
  const robotRow = (extra: Record<string, unknown> = {}): Record<string, unknown> =>
    liveRow({
      codec: 'avc1.64001f',
      clock: { basis: 'wall', stamped_by: 'device' },
      producer: 'robot-computer',
      brain_id: uuid(9),
      encoder: 'hardware',
      encoder_cpu_pct: 4.5,
      ...extra
    })

  it('reads the robot computer keys of a row', () => {
    const [row] = decodeSessionStreams(session({ streams: [robotRow()] }))

    expect(row.codec).toBe('avc1.64001f')
    expect(row.facts).toEqual({
      stamped_by: 'device',
      brain_id: uuid(9),
      encoder: 'hardware',
      encoder_cpu_pct: 4.5
    })
  })

  it('accepts a vp8 row, an upper-case profile and a row whose null keys were left out', () => {
    const rows = decodeSessionStreams(
      session({
        streams: [
          robotRow({ codec: 'vp8', encoder: 'vp8' }),
          robotRow({ codec: 'avc1.42E01F', brain_id: undefined, encoder_cpu_pct: undefined })
        ]
      })
    )

    expect(rows.map((row) => row.codec)).toEqual(['vp8', 'avc1.42E01F'])
    expect(rows[1].facts).toMatchObject({ brain_id: null, encoder_cpu_pct: null })
  })

  it.each([
    ['a codec that is not hex', { codec: 'avc1.zz0000' }],
    ['a codec that is a page', { codec: 'text/html' }],
    ['an unknown encoder', { encoder: 'h265' }],
    ['a CPU past 1600', { encoder_cpu_pct: 1601 }],
    ['a brain that is not a uuid', { brain_id: 'pi-4' }],
    ['an unknown stamp', { clock: { basis: 'wall', stamped_by: 'robot' } }]
  ])('refuses the list on %s', (_name, bad) => {
    expect(() => decodeSessionStreams(session({ streams: [robotRow(bad)] }))).toThrow()
  })

  it('keeps the codec rule of a scan row', () => {
    const scan = robotRow({ kind: 'scan', codec: 'solus.scan', width: null, height: null })

    expect(decodeSessionStreams(session({ streams: [scan] }))[0].codec).toBe('solus.scan')
  })

  it('decodes a P5 row exactly as before: no facts key', () => {
    const [row] = decodeSessionStreams(session({ streams: [liveRow()] }))

    expect(row).not.toHaveProperty('facts')
    expect(Object.keys(row)).toHaveLength(14)
  })
})

describe('cameraSessionsOf', () => {
  it("maps each part of the person's active local_media sessions to the session", () => {
    const map = cameraSessionsOf([
      session({
        subject: { kind: 'parts', root_id: null, name: 'two', part_ids: [uuid(2), uuid(4)] }
      })
    ])

    expect([...map.entries()]).toEqual([
      [uuid(2), uuid(100)],
      [uuid(4), uuid(100)]
    ])
  })

  it("leaves out a teammate's session, an ended one, another provider's and one with no subject", () => {
    const map = cameraSessionsOf([
      session({ id: uuid(101), mine: false }),
      session({ id: uuid(102), status: 'ended' }),
      session({ id: uuid(103), provider: 'parts' }),
      session({ id: uuid(104), subject: null }),
      session({ id: uuid(105), subject: undefined }),
      session({ id: uuid(106), mine: undefined })
    ])

    expect(map.size).toBe(0)
  })

  it('lets the first session win a part both name', () => {
    const map = cameraSessionsOf([session({ id: uuid(110) }), session({ id: uuid(111) })])

    expect(map.get(uuid(2))).toBe(uuid(110))
  })

  it('gives an empty map for null and for no sessions', () => {
    expect(cameraSessionsOf(null).size).toBe(0)
    expect(cameraSessionsOf([]).size).toBe(0)
  })
})

// SOLUSDEV-330 P5B-07 (spec 1.5): the person's own camera sessions a read list shows recording.
describe('recordingSessionsOf', () => {
  const recording = { run_id: uuid(900), started_at: '2026-11-21T10:01:00Z' }

  it("gives the person's own active local_media sessions that carry a recording", () => {
    const ids = recordingSessionsOf([
      session({ id: uuid(120), recording }),
      session({ id: uuid(121), recording: null }),
      session({ id: uuid(122), recording })
    ])

    expect([...ids].sort()).toEqual([uuid(120), uuid(122)])
  })

  it('leaves out a session with no recording, a teammate’s, an ended one and another provider’s', () => {
    const ids = recordingSessionsOf([
      session({ id: uuid(130), recording: null }),
      session({ id: uuid(131) }),
      session({ id: uuid(132), recording, mine: false }),
      session({ id: uuid(133), recording, mine: undefined }),
      session({ id: uuid(134), recording, status: 'ended' }),
      session({ id: uuid(135), recording, status: 'starting' }),
      session({ id: uuid(136), recording, provider: 'serial' })
    ])

    expect(ids.size).toBe(0)
  })

  it('gives an empty set for null and for no sessions', () => {
    expect(recordingSessionsOf(null).size).toBe(0)
    expect(recordingSessionsOf([]).size).toBe(0)
  })
})

describe('sessionStreamsOf (P10 review round 1: the Topology window reads them)', () => {
  it('flattens the rows of every session, in order', () => {
    const rows = sessionStreamsOf([
      session({ streams: [liveRow()] }),
      session({ id: uuid(101), streams: [endedRow()] })
    ])
    expect(rows.map((r) => r.stream_id)).toEqual([uuid(1), uuid(3)])
  })

  it('reads none of a session whose list does not decode, and keeps the others', () => {
    const rows = sessionStreamsOf([
      session({ streams: [liveRow({ codec: 'vp9' })] }),
      session({ id: uuid(101), streams: [liveRow()] })
    ])
    expect(rows.map((r) => r.stream_id)).toEqual([uuid(1)])
  })

  it('gives none for null and for no sessions', () => {
    expect(sessionStreamsOf(null)).toEqual([])
    expect(sessionStreamsOf([])).toEqual([])
  })
})
