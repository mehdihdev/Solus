// SOLUSDEV-330 P2-23: what the shell hands to the bench (live-bench.md §7, §10; workspace.md
// "Show on Live Bench"). The add queue, the menu item's request and the finding a SOL citation
// asked for are each taken once, on mount and while the bench is mounted.
import { act, renderHook, type RenderHookResult } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createBenchSession } from '../../../lib/api/resources'
import { useShellStore } from '../../workspace/shellStore'
import type { BenchItem } from '../benchScreen.types'
import { startBenchItem } from '../data/benchSessionStart'
import { useBenchLayoutStore } from '../layout/benchLayoutStore'
import { useBenchHandoffs, type BenchHandoffArgs, type BenchHandoffs } from './useBenchHandoffs'

vi.mock('../../../lib/api/resources', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../lib/api/resources')>()),
  createBenchSession: vi.fn()
}))

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = uuid(9000)
const ARM = uuid(10)
const SENSOR = uuid(20)
const NODE = uuid(30)
const shell = useShellStore
const store = useBenchLayoutStore
const items = (): BenchItem[] => store.getState().model.items

const add = vi.fn()
const openAddMenu = vi.fn()
type Props = Partial<BenchHandoffArgs>
const mount = (initial: Props = {}): RenderHookResult<BenchHandoffs, Props> =>
  renderHook(
    (props: Props) =>
      useBenchHandoffs({ projectId: PROJECT, add, openAddMenu, listShown: true, ...props }),
    { initialProps: initial }
  )

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  shell.getState().reset()
  store.getState().open({ email: null, projectId: 'reset' })
  store.getState().open({ email: 'ana@example.test', projectId: PROJECT })
})

describe('useBenchHandoffs: Show on Live Bench', () => {
  it('drains the queue on mount, each request once', () => {
    shell.getState().requestBenchAdd([
      { id: ARM, kind: 'robot' },
      { id: SENSOR, kind: 'part' }
    ])
    const { rerender } = mount()

    expect(add.mock.calls).toEqual([
      [{ id: ARM, kind: 'robot' }, 'show'],
      [{ id: SENSOR, kind: 'part' }, 'show']
    ])
    expect(shell.getState().benchAdd).toEqual([])
    rerender({})
    mount()
    expect(add).toHaveBeenCalledTimes(2)
  })

  it('drains a request that arrives while the bench is mounted', () => {
    mount()
    expect(add).not.toHaveBeenCalled()
    act(() => shell.getState().requestBenchAdd([{ id: SENSOR, kind: 'part' }]))

    expect(add.mock.calls).toEqual([[{ id: SENSOR, kind: 'part' }, 'show']])
    expect(shell.getState().benchAdd).toEqual([])
  })

  it('hands on a cad request like any other (SOLUSDEV-330 P8-13)', () => {
    shell.getState().requestBenchAdd([
      { id: NODE, kind: 'cad' },
      { id: SENSOR, kind: 'part' }
    ])
    mount()

    expect(add.mock.calls).toEqual([
      [{ id: NODE, kind: 'cad' }, 'show'],
      [{ id: SENSOR, kind: 'part' }, 'show']
    ])
    expect(shell.getState().benchAdd).toEqual([])
  })
})

describe('useBenchHandoffs: a CAD node shown on the bench (SOLUSDEV-330 P8-13)', () => {
  it('a cad request reaches the bench as a cad item by show, and survives a reload', () => {
    shell.getState().requestBenchAdd([{ id: NODE, kind: 'cad' }])
    mount({ add: (input, via) => store.getState().addItems([input], via) })
    expect(items()).toMatchObject([{ id: NODE, kind: 'cad', via: 'show' }])

    store.getState().open({ email: null, projectId: 'reset' })
    store.getState().open({ email: 'ana@example.test', projectId: PROJECT })
    expect(items()).toMatchObject([{ id: NODE, kind: 'cad', via: 'show' }])
  })

  it('a second request for the same CAD node adds nothing', () => {
    mount({ add: (input, via) => store.getState().addItems([input], via) })
    act(() => shell.getState().requestBenchAdd([{ id: NODE, kind: 'cad' }]))
    const first = items()
    act(() => shell.getState().requestBenchAdd([{ id: NODE, kind: 'cad' }]))

    expect(items()).toHaveLength(1)
    expect(items()).toBe(first)
  })

  it('a cad item posts no start: it plans no session', async () => {
    const cad: BenchItem = { id: NODE, kind: 'cad', via: 'show', added_at: 1 }

    await expect(startBenchItem(PROJECT, cad, [], [])).resolves.toEqual({ session: null })
    expect(createBenchSession).not.toHaveBeenCalled()
  })
})

describe('useBenchHandoffs: Show on Live Bench, adding', () => {
  it('adds without replacing what is on the bench', () => {
    store.getState().addItems([{ id: SENSOR, kind: 'part' }], 'menu')
    shell.getState().requestBenchAdd([{ id: ARM, kind: 'robot' }])
    mount({ add: (input, via) => store.getState().addItems([input], via) })

    expect(items()).toMatchObject([
      { id: SENSOR, kind: 'part', via: 'menu' },
      { id: ARM, kind: 'robot', via: 'show' }
    ])
  })

  it('keeps the queue until the bench is open on this project', () => {
    act(() => store.getState().open({ email: 'ana@example.test', projectId: uuid(9001) }))
    shell.getState().requestBenchAdd([{ id: SENSOR, kind: 'part' }])
    mount()
    expect(add).not.toHaveBeenCalled()
    expect(shell.getState().benchAdd).toHaveLength(1)

    act(() => store.getState().open({ email: 'ana@example.test', projectId: PROJECT }))
    expect(add).toHaveBeenCalledTimes(1)
    expect(shell.getState().benchAdd).toEqual([])
  })
})

describe('useBenchHandoffs: the menu item', () => {
  it('opens the add menu once for a request made before the bench mounted', () => {
    shell.getState().requestBenchAddMenu()
    const { rerender } = mount()
    rerender({})

    expect(openAddMenu).toHaveBeenCalledTimes(1)
    expect(shell.getState().benchAddMenu).toBe(false)
    mount()
    expect(openAddMenu).toHaveBeenCalledTimes(1)
  })

  it('opens it for a request made while mounted, and not without one', () => {
    mount()
    expect(openAddMenu).not.toHaveBeenCalled()
    act(() => shell.getState().requestBenchAddMenu())

    expect(openAddMenu).toHaveBeenCalledTimes(1)
    expect(shell.getState().benchAddMenu).toBe(false)
  })
})

describe('useBenchHandoffs: the finding hand-off', () => {
  it('passes on a finding asked for before the bench mounted, once', () => {
    shell.getState().requestBenchFinding('finding-1')
    const { result } = mount()

    expect(result.current.findingId).toBe('finding-1')
    expect(shell.getState().benchFinding).toBeNull()
    expect(mount().result.current.findingId).toBeNull()
  })

  it('passes on a finding asked for while mounted', () => {
    const { result } = mount()
    expect(result.current.findingId).toBeNull()
    act(() => shell.getState().requestBenchFinding('finding-2'))

    expect(result.current.findingId).toBe('finding-2')
    expect(shell.getState().benchFinding).toBeNull()
  })

  it('counts every hand-off, so the same finding handed over again is a new request', () => {
    const { result } = mount()
    expect(result.current.seq).toBe(0)
    act(() => shell.getState().requestBenchFinding('finding-1'))
    const first = result.current.seq
    act(() => shell.getState().requestBenchFinding('finding-1'))

    expect(result.current.findingId).toBe('finding-1')
    expect(first).toBeGreaterThan(0)
    expect(result.current.seq).toBeGreaterThan(first)
    expect(shell.getState().benchFinding).toBeNull()
  })

  it('keeps counting after a hand-off was let go, so the next one is never mistaken for it', () => {
    shell.getState().requestBenchFinding('finding-1')
    const { result, rerender } = mount()
    const first = result.current.seq
    rerender({ listShown: false })
    expect(result.current.findingId).toBeNull()

    rerender({ listShown: true })
    act(() => shell.getState().requestBenchFinding('finding-1'))
    expect(result.current.findingId).toBe('finding-1')
    expect(result.current.seq).toBeGreaterThan(first)
  })

  it('lets go of it once the findings list it opened is no longer drawn', () => {
    shell.getState().requestBenchFinding('finding-1')
    const { result, rerender } = mount()
    rerender({ listShown: false })
    expect(result.current.findingId).toBeNull()

    rerender({ listShown: true })
    expect(result.current.findingId).toBeNull()
  })

  it('holds it until the findings list can be drawn', () => {
    shell.getState().requestBenchFinding('finding-1')
    const { result, rerender } = mount({ listShown: false })
    expect(result.current.findingId).toBe('finding-1')

    rerender({ listShown: true })
    expect(result.current.findingId).toBe('finding-1')
    rerender({ listShown: false })
    expect(result.current.findingId).toBeNull()
  })

  it('forgets it when the project changes', () => {
    shell.getState().requestBenchFinding('finding-1')
    const { result, rerender } = mount()
    rerender({ projectId: uuid(9001) })

    expect(result.current.findingId).toBeNull()
  })
})
