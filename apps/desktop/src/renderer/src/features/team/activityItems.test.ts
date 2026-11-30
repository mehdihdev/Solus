import { describe, expect, it } from 'vitest'
import type { ActivityApi } from '../../lib/api/resources'
import {
  buildFeedItems,
  dayLabel,
  deltaParts,
  domainId,
  feedSummary,
  filterItems,
  groupByDay,
  sourceName,
  syncDeltas
} from './activityItems'

const NOW = Date.parse('2026-11-30T15:00:00Z')
let seq = 0

function row(
  type: string,
  payload: Record<string, unknown> = {},
  over: Partial<ActivityApi> = {}
): ActivityApi {
  seq += 1
  return {
    id: `a${seq}`,
    type,
    domain: null,
    actor_id: null,
    project_id: 'p1',
    payload,
    created_at: '2026-11-30T14:00:00Z',
    ...over
  }
}

const idle = (source: string, at = '2026-11-30T14:00:00Z'): ActivityApi =>
  row(
    'sync.completed',
    { source_id: source, entities_created: 0, entities_updated: 0, relations_created: 0 },
    { created_at: at, domain: 'code' }
  )
const changed = (source: string, created = 3): ActivityApi =>
  row('sync.completed', { source_id: source, entities_created: created }, { domain: 'mechanical' })
const failed = (source: string, code = 'rate_limited'): ActivityApi =>
  row('sync.failed', { source_id: source, code, message: 'Onshape asked us to wait' })
const person = (type = 'project.created'): ActivityApi =>
  row(type, { name: 'Rover' }, { actor_id: 'u1' })

describe('syncDeltas / deltaParts', () => {
  it('reads the counts and treats missing or non-numeric values as zero', () => {
    expect(
      syncDeltas(
        row('sync.completed', { entities_created: 2, entities_updated: 'x', relations_deleted: 1 })
      )
    ).toEqual({
      entitiesCreated: 2,
      entitiesUpdated: 0,
      relationsCreated: 0,
      relationsDeleted: 1,
      errors: 0
    })
  })

  it('names only the counts that moved, each with its tone', () => {
    expect(
      deltaParts({
        entitiesCreated: 38,
        entitiesUpdated: 12,
        relationsCreated: 1,
        relationsDeleted: 4,
        errors: 2
      })
    ).toEqual([
      { text: '+38 entities', tone: 'ok' },
      { text: '12 updated', tone: 'tx' },
      { text: '+1 relation', tone: 'ok' },
      { text: '−4 relations', tone: 'err' },
      { text: '2 item errors', tone: 'warn' }
    ])
    expect(
      deltaParts({
        entitiesCreated: 0,
        entitiesUpdated: 0,
        relationsCreated: 0,
        relationsDeleted: 0,
        errors: 0
      })
    ).toEqual([])
  })
})

describe('buildFeedItems', () => {
  it('collapses one source’s no-change syncs into a single idle run', () => {
    const items = buildFeedItems([idle('lf'), idle('lf'), idle('lf')])
    expect(items).toHaveLength(1)
    expect(items[0]).toMatchObject({ kind: 'idle', sourceId: 'lf' })
    expect(items[0].kind === 'idle' && items[0].rows).toHaveLength(3)
  })

  it('keeps interleaved sources in their own runs', () => {
    const items = buildFeedItems([idle('lf'), idle('ki'), idle('lf'), idle('ki')])
    expect(items.map((i) => i.kind === 'idle' && [i.sourceId, i.rows.length])).toEqual([
      ['lf', 2],
      ['ki', 2]
    ])
  })

  it('a change for a source ends its idle run; a team event does not', () => {
    const items = buildFeedItems([idle('lf'), person(), idle('lf'), changed('lf'), idle('lf')])
    expect(items.map((i) => i.kind)).toEqual(['idle', 'event', 'sync', 'idle'])
    expect(items[0].kind === 'idle' && items[0].rows).toHaveLength(2)
  })

  it('groups repeated failures with the same code and keeps a different code apart', () => {
    const items = buildFeedItems([failed('os'), failed('os'), failed('os', 'invalid_credentials')])
    expect(items.map((i) => i.kind === 'failed' && [i.code, i.rows.length])).toEqual([
      ['rate_limited', 2],
      ['invalid_credentials', 1]
    ])
    expect(items[0]).toMatchObject({ message: 'Onshape asked us to wait' })
  })

  it('keeps syncs with only item errors in the idle run and counts them', () => {
    const items = buildFeedItems([
      row('sync.completed', { source_id: 's', errors: 1 }),
      row('sync.completed', { source_id: 's', errors: 1 }),
      row('sync.completed', { source_id: 's' })
    ])
    expect(items).toHaveLength(1)
    expect(items[0]).toMatchObject({ kind: 'idle', erroredRuns: 2 })
  })

  it('collapses back-to-back identical changes from one source, keeping different ones apart', () => {
    const items = buildFeedItems([
      changed('lf', 2),
      changed('lf', 2),
      changed('lf', 5),
      changed('lf', 2)
    ])
    expect(
      items.map((i) => i.kind === 'sync' && [i.deltas.entitiesCreated, i.rows.length])
    ).toEqual([
      [2, 2],
      [5, 1],
      [2, 1]
    ])
  })

  it('keeps a run’s key when older rows are appended, and every key is unique', () => {
    const page1 = [idle('lf'), person(), idle('ki'), idle('lf')]
    const page2 = [idle('lf'), idle('ki'), failed('os')]
    const before = buildFeedItems(page1)
    const after = buildFeedItems([...page1, ...page2])
    expect(after.slice(0, before.length).map((i) => i.key)).toEqual(before.map((i) => i.key))
    expect(after[0].kind === 'idle' && after[0].rows).toHaveLength(3)
    expect(new Set(after.map((i) => i.key)).size).toBe(after.length)
  })

  it('passes every other row through as an event, in order', () => {
    const a = person('project.created')
    const b = person('invite.created')
    expect(buildFeedItems([a, b]).map((i) => i.kind === 'event' && i.row.id)).toEqual([a.id, b.id])
  })

  it('a sync row without a source id still groups under an unknown source', () => {
    const items = buildFeedItems([
      row('sync.completed', {}, { domain: 'code' }),
      row('sync.completed', {}, { domain: 'code' })
    ])
    expect(items).toHaveLength(1)
    expect(items[0]).toMatchObject({ kind: 'idle', sourceId: null })
  })
})

describe('filterItems', () => {
  const items = buildFeedItems([idle('lf'), changed('os'), failed('os'), person()])
  it.each([
    ['All', ['idle', 'sync', 'failed', 'event']],
    ['Changes', ['sync', 'failed']],
    ['Syncs', ['idle', 'sync', 'failed']],
    ['Team', ['event']]
  ] as const)('%s', (filter, kinds) => {
    expect(filterItems(items, filter).map((i) => i.kind)).toEqual(kinds)
  })
})

describe('dayLabel / groupByDay', () => {
  it('labels today, yesterday, then a short date (local time)', () => {
    const today = new Date(NOW)
    const yesterday = new Date(NOW - 86_400_000)
    const older = new Date(NOW - 5 * 86_400_000)
    expect(dayLabel(today.toISOString(), NOW)).toBe('TODAY')
    expect(dayLabel(yesterday.toISOString(), NOW)).toBe('YESTERDAY')
    expect(dayLabel(older.toISOString(), NOW)).toBe(
      older.toLocaleDateString('en-US', { month: 'short', day: 'numeric' }).toUpperCase()
    )
  })

  it('buckets items by their newest row, keeping order', () => {
    const y = new Date(NOW - 86_400_000).toISOString()
    const items = buildFeedItems([
      person(),
      row('invite.created', {}, { created_at: y, actor_id: 'u1' })
    ])
    const groups = groupByDay(items, NOW)
    expect(groups.map((g) => [g.label, g.items.length])).toEqual([
      [dayLabel(items[0].at, NOW), 1],
      ['YESTERDAY', 1]
    ])
  })
})

describe('sourceName / domainId', () => {
  it('names the source from the lookup, else by its domain', () => {
    expect(sourceName('s1', 'code', { s1: { name: 'lerobot', type: 'github' } })).toBe('lerobot')
    expect(sourceName('gone', 'electrical', {})).toBe('Electronics source')
    expect(sourceName(null, 'mechanical')).toBe('CAD source')
    expect(sourceName(null, null)).toBe('A source')
  })

  it('maps server domains onto the four chips', () => {
    expect(domainId('code')).toBe('sw')
    expect(domainId('electrical')).toBe('ee')
    expect(domainId('mechanical')).toBe('me')
    expect(domainId('runtime')).toBe('rt')
    expect(domainId(null)).toBeNull()
    expect(domainId('other')).toBeNull()
  })
})

describe('feedSummary', () => {
  it('finds the last change, counts runs, and flags only failures not yet followed by a sync', () => {
    const items = buildFeedItems([
      failed('os'),
      idle('lf'),
      idle('lf'),
      changed('os', 5),
      idle('ki'),
      failed('ki')
    ])
    const s = feedSummary(items)
    expect(s.lastChange?.kind === 'sync' && s.lastChange.deltas.entitiesCreated).toBe(5)
    expect(s.runs).toBe(6)
    expect(feedSummary(buildFeedItems([changed('a'), changed('a')])).runs).toBe(2)
    expect(s.idleRuns).toBe(3)
    expect(s.attention.map((f) => f.sourceId)).toEqual(['os'])
  })

  it('is empty for a feed with no syncs', () => {
    expect(feedSummary(buildFeedItems([person()]))).toEqual({
      lastChange: null,
      runs: 0,
      idleRuns: 0,
      attention: []
    })
  })
})
