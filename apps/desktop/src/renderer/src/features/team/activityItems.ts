// Turn raw activity rows into feed items (SOLUSDEV-330, activity redesign). Pure.
//
// A watched source syncs hundreds of times a day and most runs change nothing, so one
// source's no-change `sync.completed` rows collapse into an `idle` run, repeated failures
// with one code into a `failed` group, and a sync that moved the graph shows its counts.
// A run ends when the same source does something else; team events pass through.
import type { ActivityApi } from '../../lib/api/resources'
import type { DomainId } from '../../theme/tokens.constants'

export interface SyncDeltas {
  entitiesCreated: number
  entitiesUpdated: number
  relationsCreated: number
  relationsDeleted: number
  errors: number
}

export type FeedItem =
  | { kind: 'event'; key: string; at: string; row: ActivityApi }
  | {
      kind: 'sync'
      key: string
      at: string
      /** The newest run; `rows` holds every back-to-back run with this same change. */
      row: ActivityApi
      rows: ActivityApi[]
      sourceId: string | null
      deltas: SyncDeltas
    }
  | {
      kind: 'idle'
      key: string
      at: string
      rows: ActivityApi[]
      sourceId: string | null
      /** Runs in this group that reported item errors (no graph change). */
      erroredRuns: number
    }
  | {
      kind: 'failed'
      key: string
      at: string
      rows: ActivityApi[]
      sourceId: string | null
      code: string
      message: string
    }

export const FEED_FILTERS = ['All', 'Changes', 'Syncs', 'Team'] as const
export type FeedFilter = (typeof FEED_FILTERS)[number]

export interface SourceInfo {
  name: string
  type: string
}
export type SourceLookup = Readonly<Record<string, SourceInfo>>

export type DeltaTone = 'ok' | 'tx' | 'err' | 'warn'

const num = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) ? v : 0)
const str = (v: unknown): string => (typeof v === 'string' ? v : '')

export function syncDeltas(row: ActivityApi): SyncDeltas {
  const p = row.payload
  return {
    entitiesCreated: num(p.entities_created),
    entitiesUpdated: num(p.entities_updated),
    relationsCreated: num(p.relations_created),
    relationsDeleted: num(p.relations_deleted),
    errors: num(p.errors)
  }
}

const count = (n: number, one: string, many: string): string => `${n} ${n === 1 ? one : many}`

/** The counts that moved, worded for the row; empty when nothing did. */
export function deltaParts(d: SyncDeltas): { text: string; tone: DeltaTone }[] {
  const all: { n: number; text: string; tone: DeltaTone }[] = [
    {
      n: d.entitiesCreated,
      text: `+${count(d.entitiesCreated, 'entity', 'entities')}`,
      tone: 'ok'
    },
    { n: d.entitiesUpdated, text: `${d.entitiesUpdated} updated`, tone: 'tx' },
    {
      n: d.relationsCreated,
      text: `+${count(d.relationsCreated, 'relation', 'relations')}`,
      tone: 'ok'
    },
    {
      n: d.relationsDeleted,
      text: `−${count(d.relationsDeleted, 'relation', 'relations')}`,
      tone: 'err'
    },
    { n: d.errors, text: count(d.errors, 'item error', 'item errors'), tone: 'warn' }
  ]
  return all.filter((p) => p.n > 0).map(({ text, tone }) => ({ text, tone }))
}

function sourceOf(row: ActivityApi): string | null {
  const id = row.payload.source_id
  return typeof id === 'string' && id.length > 0 ? id : null
}

/** The run a sync row belongs to: its source, else (legacy rows) its domain. */
function slotOf(row: ActivityApi): string {
  return sourceOf(row) ?? `?${row.domain ?? ''}`
}

/** A sync "changed" something only when the graph moved; item errors alone don't count. */
function movedGraph(d: SyncDeltas): boolean {
  return d.entitiesCreated + d.entitiesUpdated + d.relationsCreated + d.relationsDeleted > 0
}

const errored = (row: ActivityApi): number => (syncDeltas(row).errors > 0 ? 1 : 0)

type Groupable = Exclude<FeedItem, { kind: 'event' }>

/** Which open run a row may join: same kind, and the same code or the same change. */
function joinKeyOf(item: Groupable): string {
  if (item.kind === 'failed') return `failed:${item.code}`
  if (item.kind === 'sync') return `sync:${JSON.stringify(item.deltas)}`
  return 'idle'
}

function joined(target: Groupable, row: ActivityApi): Groupable {
  const rows = [...target.rows, row]
  return target.kind === 'idle'
    ? { ...target, rows, erroredRuns: target.erroredRuns + errored(row) }
    : { ...target, rows }
}

/** Accumulates items, keeping per source the one run a next row may still join. */
class FeedBuilder {
  private readonly items: FeedItem[] = []
  /** Per source slot: the index of its latest item and the join key it accepts. */
  private readonly open = new Map<string, { index: number; joinKey: string }>()

  add(row: ActivityApi): void {
    if (row.type === 'sync.failed') this.addGroupable(row, failedItem(row))
    else if (row.type === 'sync.completed') this.addGroupable(row, completedItem(row))
    else this.items.push({ kind: 'event', key: row.id, at: row.created_at, row })
  }

  result(): FeedItem[] {
    return [...this.items]
  }

  /** Join the source's open run when it accepts this row, else start a new one. */
  private addGroupable(row: ActivityApi, fresh: Groupable): void {
    const slot = slotOf(row)
    const joinKey = joinKeyOf(fresh)
    const current = this.open.get(slot)
    const target = current?.joinKey === joinKey ? this.items[current.index] : undefined
    if (current && target && target.kind !== 'event') {
      this.items[current.index] = joined(target, row)
      return
    }
    this.open.set(slot, { index: this.items.length, joinKey })
    this.items.push(fresh)
  }
}

function failedItem(row: ActivityApi): Groupable {
  return {
    kind: 'failed',
    key: row.id,
    at: row.created_at,
    rows: [row],
    sourceId: sourceOf(row),
    code: str(row.payload.code) || 'sync_error',
    message: str(row.payload.message)
  }
}

function completedItem(row: ActivityApi): Groupable {
  const base = { key: row.id, at: row.created_at, rows: [row], sourceId: sourceOf(row) }
  const deltas = syncDeltas(row)
  return movedGraph(deltas)
    ? { ...base, kind: 'sync', row, deltas }
    : { ...base, kind: 'idle', erroredRuns: errored(row) }
}

/** Build the feed from newest-first rows; item order follows each item's newest row. */
export function buildFeedItems(rows: readonly ActivityApi[]): FeedItem[] {
  const builder = new FeedBuilder()
  for (const row of rows) builder.add(row)
  return builder.result()
}

type SyncItem = Extract<FeedItem, { kind: 'sync' }>
type FailedItem = Extract<FeedItem, { kind: 'failed' }>

export interface FeedSummary {
  /** The newest sync that moved the graph, among the loaded rows. */
  lastChange: SyncItem | null
  /** Sync rows loaded, and how many of them found nothing new. */
  runs: number
  idleRuns: number
  /** Failures that are still each source's latest sync outcome. */
  attention: FailedItem[]
}

/** What the loaded rows say about syncs; a window, never a claim about the full history. */
export function feedSummary(items: readonly FeedItem[]): FeedSummary {
  const seen = new Set<string>()
  const attention: FailedItem[] = []
  let lastChange: SyncItem | null = null
  let runs = 0
  let idleRuns = 0
  for (const item of items) {
    if (item.kind === 'event') continue
    const slot = slotOf(item.rows[0])
    if (item.kind === 'failed' && !seen.has(slot)) attention.push(item)
    seen.add(slot)
    if (item.kind === 'sync') lastChange ??= item
    runs += item.rows.length
    if (item.kind === 'idle') idleRuns += item.rows.length
  }
  return { lastChange, runs, idleRuns, attention }
}

const IN_FILTER: Record<FeedFilter, ReadonlySet<FeedItem['kind']>> = {
  All: new Set(['event', 'sync', 'idle', 'failed']),
  Changes: new Set(['sync', 'failed']),
  Syncs: new Set(['sync', 'idle', 'failed']),
  Team: new Set(['event'])
}

export function filterItems(items: readonly FeedItem[], filter: FeedFilter): FeedItem[] {
  return items.filter((i) => IN_FILTER[filter].has(i.kind))
}

const DAY_MS = 86_400_000
const startOfDay = (t: number): number => {
  const d = new Date(t)
  d.setHours(0, 0, 0, 0)
  return d.getTime()
}

/** TODAY, YESTERDAY, else a short local date ("NOV 24"). */
export function dayLabel(iso: string, now: number = Date.now()): string {
  const t = Date.parse(iso)
  if (Number.isNaN(t)) return ''
  const days = Math.round((startOfDay(now) - startOfDay(t)) / DAY_MS)
  if (days <= 0) return 'TODAY'
  if (days === 1) return 'YESTERDAY'
  return new Date(t).toLocaleDateString('en-US', { month: 'short', day: 'numeric' }).toUpperCase()
}

export function groupByDay(
  items: readonly FeedItem[],
  now: number = Date.now()
): { label: string; items: FeedItem[] }[] {
  const groups: { label: string; items: FeedItem[] }[] = []
  for (const item of items) {
    const label = dayLabel(item.at, now)
    const last = groups[groups.length - 1]
    if (last && last.label === label)
      groups[groups.length - 1] = { label, items: [...last.items, item] }
    else groups.push({ label, items: [item] })
  }
  return groups
}

const DOMAIN_IDS: Readonly<Record<string, DomainId>> = {
  code: 'sw',
  electrical: 'ee',
  mechanical: 'me',
  runtime: 'rt'
}

export function domainId(domain: string | null): DomainId | null {
  return (domain && DOMAIN_IDS[domain]) || null
}

const DOMAIN_SOURCE: Readonly<Record<string, string>> = {
  code: 'Code source',
  electrical: 'Electronics source',
  mechanical: 'CAD source',
  runtime: 'Runtime source'
}

/** The source's own name when known, else what kind of source it was. */
export function sourceName(
  sourceId: string | null,
  domain: string | null,
  lookup: SourceLookup = {}
): string {
  const known = sourceId ? lookup[sourceId] : undefined
  if (known) return known.name
  return (domain && DOMAIN_SOURCE[domain]) || 'A source'
}
