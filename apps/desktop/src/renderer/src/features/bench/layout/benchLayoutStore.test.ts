// SOLUSDEV-330 P2-09: the window model in local storage (live-bench.md Appendix A, spec 1.7).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchItem, BenchLayoutV1 } from '../benchScreen.types'
import { benchLayoutKey, parseBenchLayout, useBenchLayoutStore } from './benchLayoutStore'

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = uuid(9000)
const ROBOT = uuid(1)
const EMAIL = 'Ana@Example.test'
const KEY = benchLayoutKey(EMAIL, PROJECT) ?? ''

const store = useBenchLayoutStore

const item = (id: string, extra: Partial<BenchItem> = {}): BenchItem => ({
  id,
  kind: 'part',
  via: 'menu',
  added_at: 1,
  ...extra
})

const layoutOf = (items: BenchItem[], extra: Partial<BenchLayoutV1> = {}): BenchLayoutV1 => ({
  version: 1,
  items,
  picks: {},
  adopted: [],
  ...extra
})

const stored = (): BenchLayoutV1 => JSON.parse(localStorage.getItem(KEY) ?? 'null')

const openWith = (value: unknown): void => {
  localStorage.setItem(KEY, typeof value === 'string' ? value : JSON.stringify(value))
  store.getState().open({ email: EMAIL, projectId: PROJECT })
}

beforeEach(() => {
  localStorage.clear()
  store.getState().open({ email: null, projectId: 'reset' })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('benchLayoutKey', () => {
  it('is per person and project, with the email lower-cased', () => {
    expect(KEY).toBe(`solus.bench.layout.v1:${JSON.stringify(['ana@example.test', PROJECT])}`)
    expect(benchLayoutKey('other@example.test', PROJECT)).not.toBe(KEY)
    expect(benchLayoutKey(EMAIL, uuid(9001))).not.toBe(KEY)
    expect(benchLayoutKey(null, PROJECT)).toBeNull()
    expect(benchLayoutKey('', PROJECT)).toBeNull()
  })
})

describe('reading', () => {
  it('another email never reads this bench', () => {
    openWith(layoutOf([item(uuid(2))]))
    expect(store.getState().model.items).toHaveLength(1)
    store.getState().open({ email: 'other@example.test', projectId: PROJECT })
    expect(store.getState().model.items).toEqual([])
  })

  it('with no email nothing is read or written', () => {
    localStorage.setItem(KEY, JSON.stringify(layoutOf([item(uuid(2))])))
    const setItem = vi.spyOn(Storage.prototype, 'setItem')
    const getItem = vi.spyOn(Storage.prototype, 'getItem')
    store.getState().open({ email: undefined, projectId: PROJECT })
    store.getState().addItems([{ id: uuid(3), kind: 'part' }], 'menu')
    expect(store.getState().model.items).toHaveLength(1)
    expect(getItem).not.toHaveBeenCalled()
    expect(setItem).not.toHaveBeenCalled()
  })

  it.each([
    ['another version', JSON.stringify({ ...layoutOf([]), version: 2 })],
    ['over 65,536 characters', JSON.stringify(layoutOf([item(uuid(2))])).padEnd(65_537, ' ')],
    ['65 items', JSON.stringify(layoutOf(Array.from({ length: 65 }, (_, i) => item(uuid(i)))))],
    ['a non-UUID id', JSON.stringify(layoutOf([item('not-a-uuid')]))],
    ['not JSON', '{oops'],
    ['part_ids on a part item', JSON.stringify(layoutOf([item(uuid(2), { part_ids: [uuid(3)] })]))],
    ['an empty part_ids', JSON.stringify(layoutOf([item(ROBOT, { kind: 'robot', part_ids: [] })]))],
    ['a long pick', JSON.stringify(layoutOf([], { picks: { [uuid(2)]: 'x'.repeat(129) } }))],
    ['a pick with a bad key', JSON.stringify(layoutOf([], { picks: { nope: 'position' } }))],
    [
      'a non-finite derived',
      '{"version":1,"items":[],"picks":{},"adopted":[],"derived":{"raw":"x"}}'
    ],
    ['an unknown derived key', JSON.stringify(layoutOf([], { derived: { twin: 1 } as never }))],
    ['a scene item with a UUID id', JSON.stringify(layoutOf([item(uuid(2), { kind: 'scene' })]))],
    ['a bad via', JSON.stringify(layoutOf([item(uuid(2), { via: 'shell' as never })]))],
    [
      '201 adopted ids',
      JSON.stringify(layoutOf([], { adopted: Array.from({ length: 201 }, (_, i) => uuid(i)) }))
    ]
  ])('a value with %s starts empty and never throws', (_name, raw) => {
    expect(() => openWith(raw)).not.toThrow()
    expect(store.getState().model).toEqual(layoutOf([]))
    expect(parseBenchLayout(raw)).toEqual(layoutOf([]))
  })

  it('an item of an unknown kind is dropped and the rest kept', () => {
    const twin = { id: uuid(5), kind: 'twin', via: 'menu', added_at: 1 }
    openWith({ ...layoutOf([item(uuid(2))]), items: [twin, item(uuid(2))] })
    expect(store.getState().model.items).toEqual([item(uuid(2))])
  })

  it('a valid value round-trips with its scene item, picks, adopted and derived', () => {
    const value = layoutOf(
      [item('scene', { kind: 'scene' }), item(ROBOT, { kind: 'robot', part_ids: [uuid(2)] })],
      {
        picks: { actuators: 'current', [uuid(2)]: 'accel' },
        adopted: [uuid(7)],
        derived: { raw: 3 }
      }
    )
    expect(parseBenchLayout(JSON.stringify(value))).toEqual(value)
    expect(parseBenchLayout(null)).toEqual(layoutOf([]))
  })

  it('a pick counts code points, as the channel name it came from: 128 emoji are kept', () => {
    const value = layoutOf([item(uuid(2))], { picks: { [uuid(2)]: '\u{1F916}'.repeat(128) } })
    expect(parseBenchLayout(JSON.stringify(value))).toEqual(value)
  })
})

describe('reading twin_at (SOLUSDEV-330 P8-13)', () => {
  it('a stored model with a scene item and a twin_at key reads', () => {
    const value = layoutOf([item('scene', { kind: 'scene' }), item(uuid(2), { kind: 'cad' })], {
      twin_at: 42
    })
    expect(parseBenchLayout(JSON.stringify(value))).toEqual(value)
  })

  it('an older stored model without twin_at reads, with no twin_at', () => {
    const read = parseBenchLayout(JSON.stringify(layoutOf([item(uuid(2))])))
    expect(read).toEqual(layoutOf([item(uuid(2))]))
    expect('twin_at' in read).toBe(false)
  })

  it.each([
    ['a string', '"x"'],
    ['null', 'null']
  ])('a twin_at that is %s is discarded with the rest', (_name, at) => {
    const raw = `{"version":1,"items":[],"picks":{},"adopted":[],"twin_at":${at}}`
    expect(parseBenchLayout(raw)).toEqual(layoutOf([]))
  })
})

describe('adding', () => {
  beforeEach(() => store.getState().open({ email: EMAIL, projectId: PROJECT }))

  it('adding never replaces an item already on the bench', () => {
    store.getState().addItems([{ id: uuid(2), kind: 'part' }], 'menu')
    const first = store.getState().model.items[0]
    store.getState().addItems([{ id: uuid(2), kind: 'part' }], 'sol')
    expect(store.getState().model.items).toEqual([first])
    expect(stored().items).toEqual([first])
  })

  it('adding parts of a robot on the bench with part_ids widens the list', () => {
    store.getState().addItems([{ id: ROBOT, kind: 'robot', part_ids: [uuid(2)] }], 'menu')
    store.getState().addItems([{ id: ROBOT, kind: 'robot', part_ids: [uuid(3), uuid(2)] }], 'show')
    expect(store.getState().model.items).toHaveLength(1)
    expect(store.getState().model.items[0]).toMatchObject({
      part_ids: [uuid(2), uuid(3)],
      via: 'show'
    })
  })

  it('a widened item carries the via of the add that widened it, and keeps its place', () => {
    store.getState().addItems([{ id: ROBOT, kind: 'robot', part_ids: [uuid(2)] }], 'menu')
    const first = store.getState().model.items[0]
    // The same part again changes nothing: the item, and how it reached the bench, stay.
    store.getState().addItems([{ id: ROBOT, kind: 'robot', part_ids: [uuid(2)] }], 'sol')
    expect(store.getState().model.items[0]).toBe(first)

    // A session SOL started adds a part: SOL widened the item, so nothing is told about it.
    store.getState().addItems([{ id: ROBOT, kind: 'robot', part_ids: [uuid(3)] }], 'sol')
    expect(store.getState().model.items[0]).toEqual({
      ...first,
      part_ids: [uuid(2), uuid(3)],
      via: 'sol'
    })
    // The person then adds the whole robot from the menu: that add is theirs.
    store.getState().addItems([{ id: ROBOT, kind: 'robot' }], 'menu')
    const whole = store.getState().model.items[0]
    expect(whole.part_ids).toBeUndefined()
    expect(whole).toMatchObject({ via: 'menu', added_at: first.added_at })
    expect(stored().items).toEqual([whole])
  })

  it('adding the whole robot drops part_ids; adding parts to a whole robot keeps it whole', () => {
    store.getState().addItems([{ id: ROBOT, kind: 'robot', part_ids: [uuid(2)] }], 'menu')
    store.getState().addItems([{ id: ROBOT, kind: 'robot' }], 'menu')
    expect(store.getState().model.items[0].part_ids).toBeUndefined()
    store.getState().addItems([{ id: ROBOT, kind: 'robot', part_ids: [uuid(3)] }], 'menu')
    expect(store.getState().model.items[0].part_ids).toBeUndefined()
  })

  it('a cad item is written like a part, once per node (SOLUSDEV-330 P8-13)', () => {
    vi.spyOn(Date, 'now').mockReturnValue(55)
    expect(store.getState().addItems([{ id: uuid(2), kind: 'cad' }], 'show')).toBe(true)
    const first = store.getState().model.items
    store.getState().addItems([{ id: uuid(2), kind: 'cad', part_ids: [uuid(3)] }], 'menu')

    expect(first).toEqual([item(uuid(2), { kind: 'cad', via: 'show', added_at: 55 })])
    expect(store.getState().model.items).toBe(first)
  })

  it('a cad item survives a reload of the stored model', () => {
    store.getState().open({ email: EMAIL, projectId: PROJECT })
    store.getState().addItems([{ id: uuid(2), kind: 'cad' }], 'show')
    store.getState().open({ email: 'x@example.test', projectId: PROJECT })
    store.getState().open({ email: EMAIL, projectId: PROJECT })

    expect(store.getState().model.items).toMatchObject([{ id: uuid(2), kind: 'cad', via: 'show' }])
  })

  it('stamps via and added_at on a new item', () => {
    vi.spyOn(Date, 'now').mockReturnValue(1234)
    store.getState().addItems([{ id: uuid(2), kind: 'part' }], 'sol')
    expect(store.getState().model.items[0]).toEqual(item(uuid(2), { via: 'sol', added_at: 1234 }))
  })
})

describe('a write can never produce a value the reader discards', () => {
  beforeEach(() => store.getState().open({ email: EMAIL, projectId: PROJECT }))

  it('a 65th item is refused with full set and the stored value unchanged', () => {
    const items = Array.from({ length: 64 }, (_, i) => ({
      id: uuid(100 + i),
      kind: 'part' as const
    }))
    expect(store.getState().addItems(items, 'menu')).toBe(true)
    const before = localStorage.getItem(KEY)
    expect(store.getState().addItems([{ id: uuid(999), kind: 'part' }], 'menu')).toBe(false)
    expect(store.getState().full).toBe(true)
    expect(store.getState().model.items).toHaveLength(64)
    expect(localStorage.getItem(KEY)).toBe(before)
  })

  it('robot items whose part_ids would pass 65,536 characters are refused', () => {
    const robot = (r: number): { id: string; kind: 'robot'; part_ids: string[] } => ({
      id: uuid(r),
      kind: 'robot',
      part_ids: Array.from({ length: 64 }, (_, i) => uuid(r * 100 + i))
    })
    let r = 1
    while (store.getState().addItems([robot(r)], 'menu')) r += 1
    expect(store.getState().full).toBe(true)
    const raw = localStorage.getItem(KEY) ?? ''
    expect(raw.length).toBeLessThanOrEqual(65_536)
    expect(parseBenchLayout(raw).items).toHaveLength(r - 1)
    expect(store.getState().model.items).toHaveLength(r - 1)
  })

  it('a later successful write clears full', () => {
    const items = Array.from({ length: 64 }, (_, i) => ({
      id: uuid(100 + i),
      kind: 'part' as const
    }))
    store.getState().addItems(items, 'menu')
    store.getState().addItems([{ id: uuid(999), kind: 'part' }], 'menu')
    store.getState().removeItem(uuid(100))
    expect(store.getState().full).toBe(false)
  })

  it('adopted is trimmed to its newest 200 on write', () => {
    for (let i = 0; i < 205; i += 1) store.getState().markAdopted(uuid(i))
    const { adopted } = store.getState().model
    expect(adopted).toHaveLength(200)
    expect(adopted[0]).toBe(uuid(5))
    expect(adopted.at(-1)).toBe(uuid(204))
    expect(stored().adopted).toEqual(adopted)
  })

  it('a failed setItem sets saveFailed and keeps the change in memory', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('quota')
    })
    store.getState().addItems([{ id: uuid(2), kind: 'part' }], 'menu')
    expect(store.getState().saveFailed).toBe(true)
    expect(store.getState().model.items).toHaveLength(1)
  })
})

describe('taking off, picks and derived slots', () => {
  beforeEach(() => store.getState().open({ email: EMAIL, projectId: PROJECT }))

  it('removePart on a whole robot keeps the other parts', () => {
    store.getState().addItems([{ id: ROBOT, kind: 'robot' }], 'menu')
    store.getState().removePart(uuid(2), [uuid(2), uuid(3), uuid(4)], ROBOT)
    expect(store.getState().model.items[0]).toMatchObject({
      id: ROBOT,
      part_ids: [uuid(3), uuid(4)]
    })
  })

  it('removePart narrows a picked robot, drops a part item, and an emptied robot goes', () => {
    store.getState().addItems(
      [
        { id: ROBOT, kind: 'robot', part_ids: [uuid(2), uuid(3)] },
        { id: uuid(5), kind: 'part' }
      ],
      'menu'
    )
    store.getState().removePart(uuid(2), [uuid(2), uuid(3)], ROBOT)
    expect(store.getState().model.items[0].part_ids).toEqual([uuid(3)])
    store.getState().removePart(uuid(5), [uuid(5)], uuid(5))
    store.getState().removePart(uuid(3), [uuid(2), uuid(3)], ROBOT)
    expect(store.getState().model.items).toEqual([])
  })

  it('removePart of a plain connection takes its robot item off', () => {
    store.getState().addItems([{ id: ROBOT, kind: 'robot' }], 'menu')
    store.getState().removePart(ROBOT, [ROBOT], ROBOT)
    expect(store.getState().model.items).toEqual([])
  })

  it('removeItem takes one item off', () => {
    store.getState().addItems(
      [
        { id: uuid(2), kind: 'part' },
        { id: 'scene', kind: 'scene' }
      ],
      'menu'
    )
    store.getState().removeItem('scene')
    expect(store.getState().model.items.map((i) => i.id)).toEqual([uuid(2)])
    expect(stored().items.map((i) => i.id)).toEqual([uuid(2)])
  })

  it('setPick persists', () => {
    store.getState().setPick(uuid(2), 'current')
    store.getState().setPick('actuators', 'temperature')
    expect(stored().picks).toEqual({ [uuid(2)]: 'current', actuators: 'temperature' })
    store.getState().open({ email: 'x@example.test', projectId: PROJECT })
    store.getState().open({ email: EMAIL, projectId: PROJECT })
    expect(store.getState().model.picks[uuid(2)]).toBe('current')
  })

  it('noteDerived records a first time once and derived is cleared when the bench empties', () => {
    store.getState().addItems([{ id: uuid(2), kind: 'part' }], 'menu')
    store.getState().noteDerived('datacheck', 10)
    store.getState().noteDerived('datacheck', 20)
    expect(store.getState().model.derived).toEqual({ datacheck: 10 })
    expect(stored().derived).toEqual({ datacheck: 10 })
    store.getState().removeItem(uuid(2))
    expect(store.getState().model.derived).toBeUndefined()
  })

  it('opening the same scope again keeps the model in memory', () => {
    store.getState().open({ email: null, projectId: PROJECT })
    store.getState().addItems([{ id: uuid(2), kind: 'part' }], 'menu')
    store.getState().open({ email: null, projectId: PROJECT })
    expect(store.getState().model.items).toHaveLength(1)
  })
})

describe('the twin slot and cad items (SOLUSDEV-330 P8-13)', () => {
  beforeEach(() => store.getState().open({ email: EMAIL, projectId: PROJECT }))

  it('noteTwin records the first time once, clears it with null, and it goes when the bench empties', () => {
    store.getState().addItems([{ id: uuid(2), kind: 'cad' }], 'show')
    store.getState().noteTwin(10)
    store.getState().noteTwin(20)
    expect(store.getState().model.twin_at).toBe(10)
    expect(stored().twin_at).toBe(10)

    store.getState().noteTwin(null)
    expect('twin_at' in store.getState().model).toBe(false)
    store.getState().noteTwin(30)
    expect(store.getState().model.twin_at).toBe(30)
    store.getState().removeItem(uuid(2))
    expect('twin_at' in store.getState().model).toBe(false)
  })

  it('noteTwin with nothing to change writes nothing', () => {
    store.getState().addItems([{ id: uuid(2), kind: 'cad' }], 'show')
    const setItem = vi.spyOn(Storage.prototype, 'setItem')
    store.getState().noteTwin(null)
    store.getState().noteTwin(5)
    store.getState().noteTwin(6)
    expect(setItem).toHaveBeenCalledTimes(1)
  })

  it('removeItem of a cad item takes only it off', () => {
    store.getState().addItems(
      [
        { id: uuid(2), kind: 'part' },
        { id: uuid(3), kind: 'cad' }
      ],
      'show'
    )
    store.getState().removeItem(uuid(3))
    expect(store.getState().model.items.map((i) => [i.id, i.kind])).toEqual([[uuid(2), 'part']])
  })
})
