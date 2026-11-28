/**
 * The window model: what is on the bench, kept per person and project on this machine
 * (live-bench.md Appendix A). No `persist` middleware: the key changes with the person and the
 * project. Reading never throws and discards a value that breaks a bound; a write that would
 * produce such a value is refused (`full`), so the next load never throws a bench away.
 */
import { create } from 'zustand'
import type {
  BenchItem,
  BenchItemKind,
  BenchItemVia,
  BenchLayoutV1,
  DerivedWindow
} from '../benchScreen.types'
import { withinCodePoints } from '../data/benchText'

const KEY_PREFIX = 'solus.bench.layout.v1:'
const MAX_CHARS = 65_536
const MAX_ITEMS = 64
const MAX_PART_IDS = 64
const MAX_PICKS = 256
const MAX_PICK_CHARS = 128
const MAX_ADOPTED = 200
const SCENE_ID = 'scene'
const ACTUATORS_PICK = 'actuators'
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const KNOWN_KINDS: ReadonlySet<string> = new Set<BenchItemKind>([
  'robot',
  'part',
  'session',
  'scene',
  'cad'
])
const VIAS: ReadonlySet<string> = new Set<BenchItemVia>(['menu', 'show', 'sol'])
const DERIVED_KEYS: ReadonlySet<string> = new Set<DerivedWindow>(['topology', 'datacheck', 'raw'])

/** What a caller adds; the store stamps `via` and `added_at`. */
export interface BenchItemInput {
  id: string
  kind: BenchItemKind
  part_ids?: readonly string[]
}

export interface BenchLayoutScope {
  email: string | null | undefined
  projectId: string
}

export interface BenchLayoutState {
  /** The person and project the model belongs to, `JSON.stringify([email, projectId])`. */
  scope: string | null
  /** The local storage key; null with no email (the bench lives in memory for that visit). */
  key: string | null
  model: BenchLayoutV1
  saveFailed: boolean
  full: boolean
  open: (scope: BenchLayoutScope) => void
  /** False when the change was refused (`full`). */
  addItems: (items: readonly BenchItemInput[], via: BenchItemVia) => boolean
  removeItem: (id: string) => void
  /** `rootId`: the part's robot, so a whole-robot item can be narrowed to the other parts. */
  removePart: (partId: string, robotPartIds: readonly string[], rootId?: string | null) => void
  setPick: (key: string, signal: string) => boolean
  markAdopted: (sessionId: string) => void
  noteDerived: (kind: DerivedWindow, at: number) => void
  /** The twin window's first-appeared time: a number sets it once, null clears it. */
  noteTwin: (at: number | null) => void
}

// ---- reading ------------------------------------------------------------

type Raw = Record<string, unknown>

const emptyLayout = (): BenchLayoutV1 => ({ version: 1, items: [], picks: {}, adopted: [] })

const isRecord = (v: unknown): v is Raw => typeof v === 'object' && v !== null && !Array.isArray(v)
const isUuid = (v: unknown): v is string => typeof v === 'string' && UUID.test(v)
const isFiniteNumber = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)

function check(ok: boolean): asserts ok {
  if (!ok) throw new Error('bench layout breaks a bound')
}

function readPartIds(item: Raw): string[] | undefined {
  const ids = item.part_ids
  if (ids === undefined) return undefined
  check(item.kind === 'robot' && Array.isArray(ids))
  check(ids.length >= 1 && ids.length <= MAX_PART_IDS && ids.every(isUuid))
  return [...ids]
}

/** Null for an item of a kind this build does not know: it is dropped, the rest kept. */
function readItem(raw: unknown): BenchItem | null {
  check(isRecord(raw))
  if (typeof raw.kind !== 'string' || !KNOWN_KINDS.has(raw.kind)) return null
  const kind = raw.kind as BenchItemKind
  check(kind === 'scene' ? raw.id === SCENE_ID : isUuid(raw.id))
  check(typeof raw.via === 'string' && VIAS.has(raw.via) && isFiniteNumber(raw.added_at))
  const partIds = readPartIds(raw)
  const base = { id: raw.id as string, kind }
  const rest = { via: raw.via as BenchItemVia, added_at: raw.added_at as number }
  return partIds ? { ...base, part_ids: partIds, ...rest } : { ...base, ...rest }
}

function readPicks(raw: unknown): Record<string, string> {
  check(isRecord(raw))
  const entries = Object.entries(raw)
  check(entries.length <= MAX_PICKS)
  for (const [key, value] of entries) {
    check(key === ACTUATORS_PICK || isUuid(key))
    check(withinCodePoints(value, MAX_PICK_CHARS))
  }
  return Object.fromEntries(entries) as Record<string, string>
}

function readAdopted(raw: unknown): string[] {
  check(Array.isArray(raw) && raw.length <= MAX_ADOPTED && raw.every(isUuid))
  return [...(raw as string[])]
}

function readDerived(raw: unknown): BenchLayoutV1['derived'] {
  if (raw === undefined) return undefined
  check(isRecord(raw))
  for (const [key, value] of Object.entries(raw)) {
    check(DERIVED_KEYS.has(key) && isFiniteNumber(value))
  }
  return { ...(raw as Partial<Record<DerivedWindow, number>>) }
}

/** `twin_at` (from P8): absent, or a finite number. */
function readTwinAt(raw: unknown): Pick<BenchLayoutV1, 'twin_at'> {
  if (raw === undefined) return {}
  check(isFiniteNumber(raw))
  return { twin_at: raw }
}

/** Throws on any broken bound; keys it does not know are not carried over. */
function parseStrict(raw: string): BenchLayoutV1 {
  check(raw.length <= MAX_CHARS)
  const value: unknown = JSON.parse(raw)
  check(isRecord(value) && value.version === 1)
  check(Array.isArray(value.items) && value.items.length <= MAX_ITEMS)
  const items = (value.items as unknown[]).map(readItem).filter((i): i is BenchItem => i !== null)
  const layout = { ...emptyLayout(), items, picks: readPicks(value.picks) }
  const adopted = readAdopted(value.adopted)
  const derived = readDerived(value.derived)
  const twin = readTwinAt(value.twin_at)
  return derived ? { ...layout, adopted, derived, ...twin } : { ...layout, adopted, ...twin }
}

/** The stored value, or an empty bench when it is missing or breaks any bound. Never throws. */
export function parseBenchLayout(raw: string | null): BenchLayoutV1 {
  if (raw === null) return emptyLayout()
  try {
    return parseStrict(raw)
  } catch {
    return emptyLayout()
  }
}

/** Null with no email: nothing is read or written for that person. */
export function benchLayoutKey(email: string | null | undefined, projectId: string): string | null {
  const person = email?.toLowerCase()
  return person ? `${KEY_PREFIX}${JSON.stringify([person, projectId])}` : null
}

function load(key: string): string | null {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

function save(key: string, raw: string): boolean {
  try {
    localStorage.setItem(key, raw)
    return true
  } catch {
    return false
  }
}

/** The model as the reader reads it back, or null when the reader would discard or cut it. */
function readBack(model: BenchLayoutV1): BenchLayoutV1 | null {
  try {
    const read = parseStrict(JSON.stringify(model))
    return read.items.length === model.items.length ? read : null
  } catch {
    return null
  }
}

/** Adopted trimmed to its newest 200; `derived` and `twin_at` dropped when the bench is empty. */
function normalise(model: BenchLayoutV1): BenchLayoutV1 {
  const adopted = model.adopted.slice(-MAX_ADOPTED)
  if (model.items.length > 0) return { ...model, adopted }
  return { version: 1, items: model.items, picks: model.picks, adopted }
}

// ---- changes ------------------------------------------------------------

function withoutTwinAt(model: BenchLayoutV1): BenchLayoutV1 {
  const { version, items, picks, adopted, derived } = model
  const base = { version, items, picks, adopted }
  return derived ? { ...base, derived } : base
}

function wholeRobot(item: BenchItem): BenchItem {
  return { id: item.id, kind: item.kind, via: item.via, added_at: item.added_at }
}

/** Adding never replaces: picked parts widen, the whole robot drops `part_ids`. */
function widen(existing: BenchItem, input: BenchItemInput): BenchItem {
  if (existing.kind !== 'robot' || existing.part_ids === undefined) return existing
  if (!input.part_ids?.length) return wholeRobot(existing)
  const have = existing.part_ids
  const added = input.part_ids.filter((id, i, all) => !have.includes(id) && all.indexOf(id) === i)
  return added.length === 0 ? existing : { ...existing, part_ids: [...have, ...added] }
}

function newItem(input: BenchItemInput, via: BenchItemVia, now: number): BenchItem {
  const base = { id: input.id, kind: input.kind }
  const ids = input.kind === 'robot' ? [...new Set(input.part_ids ?? [])] : []
  return ids.length > 0
    ? { ...base, part_ids: ids, via, added_at: now }
    : { ...base, via, added_at: now }
}

function mergeItem(
  items: readonly BenchItem[],
  input: BenchItemInput,
  via: BenchItemVia,
  now: number
): readonly BenchItem[] {
  const at = items.findIndex((i) => i.kind === input.kind && i.id === input.id)
  if (at < 0) return [...items, newItem(input, via, now)]
  const merged = widen(items[at], input)
  if (merged === items[at]) return items
  // A widened item carries the via of the add that widened it (a widening by SOL is SOL's add,
  // and nothing is told about it); `added_at` stays, so its window keeps its place.
  const widened: BenchItem = { ...merged, via }
  return items.map((it, i) => (i === at ? widened : it))
}

function withoutPart(
  item: BenchItem,
  partId: string,
  robotPartIds: readonly string[],
  rootId: string | null
): BenchItem[] {
  if (item.kind === 'part') return item.id === partId ? [] : [item]
  if (item.kind !== 'robot') return [item]
  const current = item.part_ids ?? (item.id === rootId ? robotPartIds : null)
  if (current === null || !current.includes(partId)) return [item]
  const rest = current.filter((id) => id !== partId)
  return rest.length === 0 ? [] : [{ ...item, part_ids: [...rest] }]
}

export const useBenchLayoutStore = create<BenchLayoutState>()((set, get) => {
  /** Write a change, or refuse it with `full` set and the last value kept. */
  const commit = (next: BenchLayoutV1): boolean => {
    const model = readBack(normalise(next))
    if (model === null) {
      set({ full: true })
      return false
    }
    const { key } = get()
    const saved = key === null || save(key, JSON.stringify(model))
    set({ model, full: false, saveFailed: !saved })
    return true
  }

  return {
    scope: null,
    key: null,
    model: emptyLayout(),
    saveFailed: false,
    full: false,
    open: ({ email, projectId }) => {
      const scope = JSON.stringify([email?.toLowerCase() || null, projectId])
      if (get().scope === scope) return
      const key = benchLayoutKey(email, projectId)
      const model = key === null ? emptyLayout() : parseBenchLayout(load(key))
      set({ scope, key, model, full: false, saveFailed: false })
    },
    addItems: (items, via) => {
      const { model } = get()
      const now = Date.now()
      const next = items.reduce<readonly BenchItem[]>(
        (acc, input) => mergeItem(acc, input, via, now),
        model.items
      )
      return next === model.items ? true : commit({ ...model, items: [...next] })
    },
    removeItem: (id) => {
      const { model } = get()
      commit({ ...model, items: model.items.filter((i) => i.id !== id) })
    },
    removePart: (partId, robotPartIds, rootId = null) => {
      const { model } = get()
      const items = model.items.flatMap((i) => withoutPart(i, partId, robotPartIds, rootId))
      commit({ ...model, items })
    },
    setPick: (key, signal) => {
      const { model } = get()
      return commit({ ...model, picks: { ...model.picks, [key]: signal } })
    },
    markAdopted: (sessionId) => {
      const { model } = get()
      if (model.adopted.includes(sessionId)) return
      commit({ ...model, adopted: [...model.adopted, sessionId] })
    },
    noteDerived: (kind, at) => {
      const { model } = get()
      if (model.derived?.[kind] !== undefined) return
      commit({ ...model, derived: { ...model.derived, [kind]: at } })
    },
    noteTwin: (at) => {
      const { model } = get()
      if ((at === null) === (model.twin_at === undefined)) return
      commit(at === null ? withoutTwinAt(model) : { ...model, twin_at: at })
    }
  }
})
