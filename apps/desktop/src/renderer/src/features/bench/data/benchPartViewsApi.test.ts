// SOLUSDEV-330 P2-10: the part-views read (bench-sessions.md §13), decoded strictly.
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../../lib/api/client'
import type { PartView, PartViews } from '../benchScreen.types'
import { decodePartViews, fetchPartViews } from './benchPartViewsApi'

vi.mock('../../../lib/api/client', () => ({ api: { request: vi.fn() } }))

/** The server's wire fixture (`T/test_bench_part_view_wire.py` writes it; never edited here). */
const WIRE_FIXTURE = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../../../../../../../../packages/api/tests/fixtures/bench_wire/part_views.json'
)
const wire = (): PartViews => JSON.parse(readFileSync(WIRE_FIXTURE, 'utf8')) as PartViews
const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`

/** The fixture with its first part changed. */
const withPart = (change: (part: PartView) => unknown): unknown => {
  const views = wire()
  return { ...views, parts: [change(views.parts[0]), ...views.parts.slice(1)] }
}
const refuses = (value: unknown): void => {
  expect(() => decodePartViews(value)).toThrow(/Invalid part views/)
}

beforeEach(() => vi.clearAllMocks())

describe('decodePartViews', () => {
  it('decodes the server fixture unchanged, an absent cad_link read as null', () => {
    const views = decodePartViews(wire())

    expect(views).toEqual({
      ...wire(),
      parts: wire().parts.map((part) => ({ ...part, cad_link: part.cad_link ?? null }))
    })
    expect(views.complete).toBe(true)
    expect(views.parts.map((part) => part.name)).toEqual([
      'shoulder',
      'elbow',
      'wrist',
      'bench sensor',
      'test rig'
    ])
    expect(views.parts[0].status).toEqual({
      kind: 'connected',
      at: null,
      session_id: uuid(30)
    })
    expect(views.parts[3].status.kind).toBe('last_seen')
    expect(views.parts[4].plain).toBe(true)
  })

  it('refuses an unknown key at every level', () => {
    refuses({ ...wire(), extra: 1 })
    refuses(withPart((part) => ({ ...part, secret: 'x' })))
    refuses(withPart((part) => ({ ...part, status: { ...part.status, note: 'x' } })))
    refuses(withPart((part) => ({ ...part, channels: [{ ...part.channels[0], colour: 'red' }] })))
    refuses(withPart((part) => ({ ...part, limits: [{ ...part.limits[0], why: 'x' }] })))
    refuses(withPart((part) => ({ ...part, subassembly: { id: uuid(20), name: 'Arm', depth: 1 } })))
  })

  it('refuses a missing key and a value that is not an object', () => {
    refuses(null)
    refuses([])
    refuses({ parts: [] })
    refuses(withPart((part) => ({ ...part, truncated: undefined })))
    refuses(withPart((part) => ({ ...part, entity_id: 'not-an-id' })))
  })
})

describe('the caps and closed words of a part view', () => {
  it('refuses a 257th part and takes 256', () => {
    const part = wire().parts[0]
    const parts = (count: number): PartView[] =>
      Array.from({ length: count }, (_, n) => ({ ...part, entity_id: uuid(1000 + n) }))

    expect(decodePartViews({ parts: parts(256), complete: false }).parts).toHaveLength(256)
    refuses({ parts: parts(257), complete: false })
  })

  it("counts a name's length in code points, as the server does", () => {
    const robot = '\u{1F916}'
    const named = (name: string): unknown => withPart((part) => ({ ...part, name }))
    const channelNamed = (name: string): unknown =>
      withPart((part) => ({ ...part, channels: [{ ...part.channels[0], name }] }))

    const decoded = decodePartViews(named(robot.repeat(160)))
    expect(decoded.parts[0].name).toBe(robot.repeat(160))
    refuses(named(robot.repeat(161)))
    expect(decodePartViews(channelNamed(robot.repeat(128))).parts[0].channels[0].name).toBe(
      robot.repeat(128)
    )
    refuses(channelNamed(robot.repeat(129)))
    const keyed = withPart((part) => ({ ...part, device_keys: [robot.repeat(256)] }))
    expect(decodePartViews(keyed).parts[0].device_keys).toEqual([robot.repeat(256)])
    refuses(named('x'.repeat(161)))
    refuses(named(''))
  })

  it('refuses a 65th channel, a 65th bound and a 9th device key', () => {
    const repeat = <T>(item: T, count: number): T[] => Array.from({ length: count }, () => item)

    refuses(withPart((part) => ({ ...part, channels: repeat(part.channels[0], 65) })))
    refuses(withPart((part) => ({ ...part, limits: repeat(part.limits[0], 65) })))
    refuses(withPart((part) => ({ ...part, bands: repeat(part.bands[0], 65) })))
    refuses(withPart((part) => ({ ...part, device_keys: repeat('arm/shoulder', 9) })))
    expect(
      decodePartViews(withPart((part) => ({ ...part, channels: repeat(part.channels[0], 64) })))
        .parts[0].channels
    ).toHaveLength(64)
  })

  it('refuses a non-finite bound and a non-finite display range', () => {
    for (const bad of [Number.POSITIVE_INFINITY, Number.NaN, '1.5']) {
      refuses(withPart((part) => ({ ...part, limits: [{ ...part.limits[0], hi: bad }] })))
      refuses(withPart((part) => ({ ...part, bands: [{ ...part.bands[1], hz: bad }] })))
      refuses(
        withPart((part) => ({
          ...part,
          channels: [{ ...part.channels[0], range: { min: bad, max: 90 } }]
        }))
      )
    }
  })

  it('refuses an unknown status kind, slot and role', () => {
    refuses(withPart((part) => ({ ...part, status: { ...part.status, kind: 'not_seen' } })))
    refuses(withPart((part) => ({ ...part, status: { ...part.status, at: 'yesterday' } })))
    refuses(withPart((part) => ({ ...part, limits: [{ ...part.limits[0], slot: 'ceiling' }] })))
    refuses(withPart((part) => ({ ...part, channels: [{ ...part.channels[0], role: 'main' }] })))
  })

  it('refuses an unknown display: this is a REST read, not the stream', () => {
    refuses(
      withPart((part) => ({ ...part, channels: [{ ...part.channels[0], display: 'hologram' }] }))
    )
  })
})

describe("a part view's cad_link (SOLUSDEV-330 P8-12, spec 1.10)", () => {
  const live = {
    state: 'live',
    cad_node_id: uuid(40),
    name: 'upper arm',
    reason: null,
    broken_at: null
  }
  const broken = {
    state: 'broken',
    cad_node_id: uuid(41),
    name: 'gripper',
    reason: 'removed_from_cad',
    broken_at: '2026-11-20T10:00:00Z'
  }
  const linked = (cadLink: unknown): unknown => withPart((part) => ({ ...part, cad_link: cadLink }))

  it('decodes a live link, a broken one and none', () => {
    expect(decodePartViews(linked(live)).parts[0].cad_link).toEqual(live)
    expect(decodePartViews(linked(broken)).parts[0].cad_link).toEqual(broken)
    expect(
      decodePartViews(linked({ ...broken, reason: 'link_retracted' })).parts[0].cad_link?.reason
    ).toBe('link_retracted')
    expect(decodePartViews(linked(null)).parts[0].cad_link).toBeNull()
  })

  it('reads an absent cad_link as null', () => {
    const views = decodePartViews(wire())

    expect(views.parts.every((part) => part.cad_link === null)).toBe(true)
  })

  it('refuses an unknown state, an unknown reason, a broken link without a reason and a live one with one', () => {
    refuses(linked({ ...live, state: 'stale' }))
    refuses(linked({ ...broken, reason: 'source_disconnected' }))
    refuses(linked({ ...broken, reason: null }))
    refuses(linked({ ...live, reason: 'removed_from_cad' }))
    refuses(linked({ ...live, extra: 1 }))
    refuses(linked({ ...live, name: 'x'.repeat(161) }))
    refuses(linked({ ...live, cad_node_id: 'node' }))
    refuses(linked({ ...broken, broken_at: 'yesterday' }))
  })
})

describe('fetchPartViews', () => {
  it('reads every visible row through the typed client, with no root_id', async () => {
    vi.mocked(api.request).mockResolvedValue(wire())

    const views = await fetchPartViews('p 1')

    expect(api.request).toHaveBeenCalledTimes(1)
    expect(api.request).toHaveBeenCalledWith('/projects/p%201/bench/part-views')
    expect(views.parts).toHaveLength(5)
  })

  it('sends root_id only when asked, once per root', async () => {
    vi.mocked(api.request).mockResolvedValue({ parts: [], complete: true })

    await fetchPartViews('p', [])
    expect(api.request).toHaveBeenLastCalledWith('/projects/p/bench/part-views')

    await fetchPartViews('p', [uuid(10), uuid(11)])
    expect(api.request).toHaveBeenLastCalledWith(
      `/projects/p/bench/part-views?root_id=${uuid(10)}&root_id=${uuid(11)}`
    )
  })

  it('throws on a response it cannot read safely, and passes a refusal on', async () => {
    vi.mocked(api.request).mockResolvedValue({ parts: [{ name: 'x' }], complete: true })
    await expect(fetchPartViews('p')).rejects.toThrow(/Invalid part views/)

    vi.mocked(api.request).mockRejectedValue(new Error('unreachable'))
    await expect(fetchPartViews('p')).rejects.toThrow('unreachable')
  })
})
