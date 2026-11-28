// SOLUSDEV-330 P2-10, P3-09: a session's link rows as the bench reads them (bench-sessions.md §7),
// with the P3 clock keys (brain_id, delay_ms, resets, wraps, clock).
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import type { SessionLink } from '../benchScreen.types'
import { linkRows } from './benchLinkRows'

/** The server's wire fixture (`T/test_session_clock_wire.py` writes it; never edited here). */
const LINKS_FIXTURE = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../../../../../../../../packages/api/tests/fixtures/bench_wire/session_links.json'
)
const wireLinks = (): Record<string, unknown>[] =>
  JSON.parse(readFileSync(LINKS_FIXTURE, 'utf8')) as Record<string, unknown>[]

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`

const P2_KEYS = [
  'source',
  'device_ref',
  'label',
  'carrier',
  'status',
  'rate_hz',
  'packets',
  'dropped',
  'lost_pct',
  'last_at',
  'resolved'
]
const P3_KEYS = ['brain_id', 'delay_ms', 'resets', 'wraps', 'clock']

const link = (extra: Partial<SessionLink> = {}): SessionLink => ({
  source: 'serial:usb-adapter-a',
  device_ref: 'serial:usb-adapter-a',
  label: null,
  carrier: 'serial',
  status: 'connected',
  rate_hz: 50,
  packets: 1200,
  dropped: 0,
  lost_pct: 0,
  last_at: '2026-11-18T10:00:04Z',
  resolved: true,
  brain_id: null,
  delay_ms: null,
  resets: 0,
  wraps: 0,
  clock: null,
  ...extra
})
/** The row as the server dumps it: keys the bench does not read ride along. */
const wireRow = (extra: Record<string, unknown> = {}): Record<string, unknown> => ({
  ...link(),
  error: null,
  out_of_order: 2,
  clock: { offset_ms: 4 },
  ...extra
})
const CLOCK = {
  state: 'aligned',
  basis: 'since_boot',
  stamped_by: 'device',
  offset_ms: 1794128400123.5,
  jitter_ms: 2.5,
  method: 'arrival_min',
  measured_at: '2026-11-19T08:59:58.250000Z'
}
const session = (n: number, extra: Partial<BenchSession> = {}): BenchSession => ({
  id: uuid(100 + n),
  mode: 'real',
  provider: 'robot',
  status: 'active',
  link: 'streaming',
  label: 'arm',
  created_at: '2026-11-18T10:00:00Z',
  ended_at: null,
  device: null,
  device_ids: [],
  counts: { ingested: 0, unresolved: 0 },
  last_summary: null,
  mine: true,
  links: [wireRow()],
  ...extra
})

describe('linkRows', () => {
  it('decodes each session link to a SessionLink and ignores the other keys', () => {
    const rows = linkRows([session(1)])

    expect(rows).toEqual([{ sessionId: uuid(101), mine: true, link: link() }])
    expect(Object.keys(rows[0].link)).toEqual([...P2_KEYS, ...P3_KEYS])
  })

  it('keeps the rows of every session, in session order, with whose session it is', () => {
    const rows = linkRows([
      session(1),
      session(2, {
        mine: false,
        mode: 'sim',
        links: [
          wireRow({
            source: 'sim/arm',
            device_ref: null,
            carrier: 'sim',
            dropped: null,
            lost_pct: null
          })
        ]
      })
    ])

    expect(rows.map((row) => [row.sessionId, row.mine, row.link.source])).toEqual([
      [uuid(101), true, 'serial:usb-adapter-a'],
      [uuid(102), false, 'sim/arm']
    ])
    expect(rows[1].link.dropped).toBeNull()
  })

  it('drops a malformed row and keeps the others', () => {
    const rows = linkRows([
      session(1, {
        links: [
          'not a row',
          null,
          wireRow({ source: '' }),
          wireRow({ status: 'fine' }),
          wireRow({ carrier: 'pigeon' }),
          wireRow({ packets: -1 }),
          wireRow({ rate_hz: Number.NaN }),
          wireRow({ last_at: 'a moment ago' }),
          wireRow({ resolved: undefined }),
          wireRow({ source: 'serial:usb-adapter-b', status: 'stale' })
        ]
      })
    ])

    expect(rows.map((row) => row.link.source)).toEqual(['serial:usb-adapter-b'])
    expect(rows[0].link.status).toBe('stale')
  })

  it('keeps at most 16 rows per session', () => {
    const many = Array.from({ length: 40 }, (_, n) => wireRow({ source: `board-${n}` }))

    const rows = linkRows([session(1, { links: many }), session(2, { links: many })])

    expect(rows).toHaveLength(32)
    expect(rows[15].link.source).toBe('board-15')
    expect(rows[16].sessionId).toBe(uuid(102))
  })

  it('lists nothing for no sessions, a session with no links and an ended session', () => {
    expect(linkRows(null)).toEqual([])
    expect(linkRows([])).toEqual([])
    expect(linkRows([session(1, { links: undefined }), session(2, { links: [] })])).toEqual([])
    expect(linkRows([session(3, { status: 'ended' })])).toEqual([])
    expect(linkRows([session(4, { mine: undefined })])[0].mine).toBe(false)
  })
})

describe('the carrier of a link row', () => {
  it('decodes the local carrier of a camera link (P5-04)', () => {
    const rows = linkRows([
      session(1, {
        links: [wireRow({ source: 'bench_cam', device_ref: 'bench_cam', carrier: 'local' })]
      })
    ])

    expect(rows).toHaveLength(1)
    expect(rows[0].link.carrier).toBe('local')
  })
})

describe('the P3 clock keys of a link row', () => {
  it("decodes every row of the server's wire fixture with its five P3 keys", () => {
    const fixture = wireLinks()

    const rows = linkRows([session(1, { links: fixture })])

    expect(rows).toHaveLength(fixture.length)
    rows.forEach(({ link: decoded }, n) => {
      expect(Object.keys(decoded)).toEqual([...P2_KEYS, ...P3_KEYS])
      for (const key of [...P2_KEYS, ...P3_KEYS])
        expect(decoded).toHaveProperty(key, fixture[n][key])
    })
    expect(rows[0].link.brain_id).toBe(uuid(1))
    expect(rows[1].link.clock?.basis).toBe('since_boot')
    expect(rows[3].link.delay_ms).toBe(3012.5)
    expect(rows[4].link.clock).toBeNull()
  })

  it('reads the P2 defaults when the P3 keys are absent', () => {
    const p2Only = Object.fromEntries(P2_KEYS.map((key) => [key, link()[key as keyof SessionLink]]))

    const rows = linkRows([session(1, { links: [p2Only] })])

    expect(rows.map((row) => row.link)).toEqual([link()])
  })

  it('keeps a row whose clock is malformed and reads its clock unknown', () => {
    const rows = linkRows([
      session(1, {
        links: [
          wireRow({ clock: { offset_ms: 4 } }),
          wireRow({ clock: { ...CLOCK, extra: 1 } }),
          wireRow({ clock: { ...CLOCK, state: 'drifting' } }),
          wireRow({ clock: { ...CLOCK, jitter_ms: -1 } }),
          wireRow({ clock: { ...CLOCK, method: 'm'.repeat(33) } }),
          wireRow({ clock: { ...CLOCK, measured_at: '2026-11-19T08:59:58' } }),
          wireRow({ clock: 'aligned' })
        ]
      })
    ])

    expect(rows).toHaveLength(7)
    expect(rows.every((row) => row.link.clock === null)).toBe(true)
  })

  it('reads a full clock, copied, and a null one', () => {
    const rows = linkRows([
      session(1, { links: [wireRow({ clock: CLOCK }), wireRow({ clock: null })] })
    ])

    expect(rows[0].link.clock).toEqual(CLOCK)
    expect(rows[0].link.clock).not.toBe(CLOCK)
    expect(rows[1].link.clock).toBeNull()
  })

  it('drops a row whose other P3 key is malformed', () => {
    const rows = linkRows([
      session(1, {
        links: [
          wireRow({ delay_ms: '2' }),
          wireRow({ delay_ms: Number.POSITIVE_INFINITY }),
          wireRow({ brain_id: 'brain-1' }),
          wireRow({ resets: -1 }),
          wireRow({ wraps: 1.5 }),
          wireRow({ resets: null }),
          wireRow({ source: 'serial:usb-adapter-b', brain_id: uuid(7), delay_ms: 2, resets: 1 })
        ]
      })
    ])

    expect(rows.map((row) => row.link.source)).toEqual(['serial:usb-adapter-b'])
    expect(rows[0].link).toMatchObject({ brain_id: uuid(7), delay_ms: 2, resets: 1, wraps: 0 })
  })
})

describe('the length of a link label', () => {
  it('counts a label in code points: 160 emoji are kept and 161 dropped', () => {
    const rows = linkRows([
      session(1, {
        links: [
          wireRow({ label: '\u{1F916}'.repeat(160) }),
          wireRow({ source: 'serial:usb-adapter-b', label: '\u{1F916}'.repeat(161) })
        ]
      })
    ])

    expect(rows.map((row) => row.link.source)).toEqual(['serial:usb-adapter-a'])
    expect(rows[0].link.label).toBe('\u{1F916}'.repeat(160))
  })
})

describe('the P10 keys of a robot link row (P10-22)', () => {
  const robotRow = (extra: Record<string, unknown> = {}): Record<string, unknown> =>
    wireRow({
      source: 'ssh:SHA256:abc',
      device_ref: 'ssh:SHA256:abc',
      carrier: 'udp',
      late: 3,
      rejected: 1,
      fallback_reason: null,
      error: "The robot computer's streamer stopped.",
      encoders: ['x264'],
      via_brain_id: null,
      ...extra
    })

  it('reads the facts of a robot link row and keeps its P2 and P3 keys', () => {
    const rows = linkRows([session(1, { links: [robotRow()] })])

    expect(rows[0].link).toEqual({
      ...link({ source: 'ssh:SHA256:abc', device_ref: 'ssh:SHA256:abc', carrier: 'udp' }),
      facts: {
        late: 3,
        rejected: 1,
        fallback_reason: null,
        error: "The robot computer's streamer stopped.",
        encoders: ['x264'],
        via_brain_id: null
      }
    })
  })

  it('keeps the row when a P10 key is malformed and reads that key alone as its default', () => {
    const rows = linkRows([
      session(1, { links: [robotRow({ late: -1, fallback_reason: 'udp_lost' })] })
    ])

    expect(rows).toHaveLength(1)
    expect(rows[0].link.facts).toMatchObject({ late: 0, fallback_reason: null, rejected: 1 })
  })

  it('decodes a P2 row exactly as before: no facts key', () => {
    const rows = linkRows([session(1)])

    expect(rows[0].link).toEqual(link())
    expect(rows[0].link).not.toHaveProperty('facts')
  })
})
