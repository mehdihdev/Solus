// SOLUSDEV-330 P2-09: a SOL-started session joins the window model once (live-bench.md Appendix A).
import { renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import { useBenchLayoutStore } from './benchLayoutStore'
import { sessionAdoptionItems, useAdoptSolSessions } from './useAdoptSolSessions'

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const ROBOT = uuid(1)
const PART = uuid(2)
const OTHER = uuid(3)
const store = useBenchLayoutStore

type Subject = NonNullable<BenchSession['subject']>

const session = (n: number, extra: Partial<BenchSession> = {}): BenchSession => ({
  id: uuid(100 + n),
  mode: 'real',
  provider: 'robot',
  status: 'active',
  link: 'streaming',
  label: 'Rover',
  created_at: '2026-11-18T10:00:00Z',
  ended_at: null,
  device: null,
  device_ids: [],
  counts: { ingested: 0, unresolved: 0 },
  last_summary: null,
  mine: true,
  started_via: 'sol',
  subject: { kind: 'robot', root_id: ROBOT, name: 'Rover', part_ids: [] },
  ...extra
})

const subject = (
  kind: Subject['kind'],
  rootId: string | null,
  partIds: string[] = []
): Subject => ({
  kind,
  root_id: rootId,
  name: 'x',
  part_ids: partIds
})

beforeEach(() => {
  localStorage.clear()
  store.getState().open({ email: null, projectId: 'reset' })
  store.getState().open({ email: 'ana@example.test', projectId: uuid(9000) })
})

describe('sessionAdoptionItems', () => {
  it('maps each subject kind to its items', () => {
    const of = (s: Subject | null): unknown => sessionAdoptionItems(session(1, { subject: s }))
    expect(of(subject('robot', ROBOT))).toEqual([{ id: ROBOT, kind: 'robot' }])
    expect(of(subject('part', PART, [PART]))).toEqual([{ id: PART, kind: 'part' }])
    expect(of(subject('parts', ROBOT, [PART, OTHER]))).toEqual([
      { id: ROBOT, kind: 'robot', part_ids: [PART, OTHER] }
    ])
    expect(of(subject('parts', null, [PART, OTHER]))).toEqual([
      { id: PART, kind: 'part' },
      { id: OTHER, kind: 'part' }
    ])
    expect(of(subject('scene', null))).toEqual([{ id: uuid(101), kind: 'session' }])
    expect(of(subject('device', null))).toEqual([{ id: uuid(101), kind: 'session' }])
    expect(of(null)).toEqual([{ id: uuid(101), kind: 'session' }])
  })
})

describe('useAdoptSolSessions', () => {
  it('a session with mine and started_via sol is added once with via sol', () => {
    const sessions = [session(1)]
    const { rerender } = renderHook(({ list }) => useAdoptSolSessions(list), {
      initialProps: { list: sessions }
    })
    rerender({ list: [...sessions] })
    const { items, adopted } = store.getState().model
    expect(items).toEqual([expect.objectContaining({ id: ROBOT, kind: 'robot', via: 'sol' })])
    expect(adopted).toEqual([uuid(101)])
  })

  it.each(['hardware', 'bench', 'sim', 'api'] as const)(
    'a session started via %s is not adopted',
    (via) => {
      renderHook(() => useAdoptSolSessions([session(1, { started_via: via })]))
      expect(store.getState().model.items).toEqual([])
      expect(store.getState().model.adopted).toEqual([])
    }
  )

  it("a teammate's SOL session is not adopted, nor an ended one", () => {
    renderHook(() =>
      useAdoptSolSessions([session(1, { mine: false }), session(2, { status: 'ended' })])
    )
    expect(store.getState().model.items).toEqual([])
  })

  it('taken off, it does not come back', () => {
    const sessions = [session(1)]
    const { rerender } = renderHook(({ list }) => useAdoptSolSessions(list), {
      initialProps: { list: sessions }
    })
    store.getState().removeItem(ROBOT)
    rerender({ list: [...sessions] })
    expect(store.getState().model.items).toEqual([])
  })
})

describe('useAdoptSolSessions: marked adopted only when the bench took it', () => {
  it('a SOL session the full bench refused is not marked adopted, and joins once there is room', () => {
    const many = Array.from({ length: 64 }, (_, n) => ({
      id: uuid(1000 + n),
      kind: 'part' as const
    }))
    store.getState().addItems(many, 'menu')
    const { rerender } = renderHook(({ list }) => useAdoptSolSessions(list), {
      initialProps: { list: [session(1)] }
    })
    expect(store.getState().model.items).toHaveLength(64)
    expect(store.getState().model.items.some((item) => item.id === ROBOT)).toBe(false)
    expect(store.getState().model.adopted).toEqual([])
    // The header says the bench is full: the person knows why the session is not there.
    expect(store.getState().full).toBe(true)

    store.getState().removeItem(uuid(1000))
    // The session list is read again every five seconds: a new array each time.
    rerender({ list: [session(1)] })
    expect(store.getState().model.items).toContainEqual(
      expect.objectContaining({ id: ROBOT, kind: 'robot', via: 'sol' })
    )
    expect(store.getState().model.adopted).toEqual([uuid(101)])
    expect(store.getState().full).toBe(false)
  })

  it('marks a SOL session adopted when what it carries is on the bench already', () => {
    store.getState().addItems([{ id: ROBOT, kind: 'robot' }], 'menu')
    renderHook(() => useAdoptSolSessions([session(1)]))

    expect(store.getState().model.adopted).toEqual([uuid(101)])
    expect(store.getState().model.items).toMatchObject([{ id: ROBOT, via: 'menu' }])
  })
})

describe('useAdoptSolSessions: when it looks', () => {
  it('adopts nothing before the bench is opened, nor from an unknown session list', () => {
    store.setState({ scope: null })
    const before = renderHook(() => useAdoptSolSessions([session(1)]))
    expect(store.getState().model.items).toEqual([])
    before.unmount()
    store.getState().open({ email: 'ana@example.test', projectId: uuid(9001) })
    renderHook(() => useAdoptSolSessions(null))
    expect(store.getState().model.items).toEqual([])
  })

  it('adopts a SOL session that appears later', () => {
    const { rerender } = renderHook(({ list }) => useAdoptSolSessions(list), {
      initialProps: { list: [] as BenchSession[] }
    })
    rerender({ list: [session(4, { subject: subject('part', PART, [PART]) })] })
    expect(store.getState().model.items).toEqual([
      expect.objectContaining({ id: PART, kind: 'part', via: 'sol' })
    ])
  })
})
