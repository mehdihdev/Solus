// SOLUSDEV-330 P2-10: the bench's one part-views read (live-bench.md Appendix B, "Part views").
import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { findingsLiveKey } from '../../graph/useFindings'
import { bumpLive } from '../../live/testBump'
import type { PartView, PartViews } from '../benchScreen.types'
import { fetchPartViews } from './benchPartViewsApi'
import { partViewsSignature, useBenchPartViews } from './useBenchPartViews'

vi.mock('./benchPartViewsApi', () => ({ fetchPartViews: vi.fn() }))
const read = vi.mocked(fetchPartViews)

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const view = (n: number): PartView => ({ entity_id: uuid(n), name: `part ${n}` }) as PartView
const answer = (ids: number[], complete = true): PartViews => ({ parts: ids.map(view), complete })
const session = (n: number, extra: Partial<BenchSession> = {}): BenchSession =>
  ({ id: uuid(100 + n), status: 'active', part_ids: [], ...extra }) as BenchSession
const flush = (): Promise<void> => act(async () => {})
type Props = { project: string | null; signature: string }
const mount = (
  project: string | null = 'p',
  signature = 'a'
): ReturnType<typeof renderHook<ReturnType<typeof useBenchPartViews>, Props>> =>
  renderHook((props: Props) => useBenchPartViews(props.project, props.signature), {
    initialProps: { project, signature }
  })

beforeEach(() => {
  vi.clearAllMocks()
  useWorkspaceStore.getState().reset()
  useAuthStore.setState({ status: 'authenticated', user: { email: 'ana@example.test' } })
  read.mockResolvedValue(answer([11, 12]))
})

describe('useBenchPartViews', () => {
  it('reads every visible row once on mount, with no root_id', async () => {
    const { result, rerender } = mount()
    expect(result.current).toMatchObject({ views: [], loaded: false, failed: false })
    await flush()

    expect(read.mock.calls).toEqual([['p']])
    expect(result.current).toMatchObject({
      views: [view(11), view(12)],
      complete: true,
      loaded: true,
      failed: false
    })

    rerender({ project: 'p', signature: 'a' })
    rerender({ project: 'p', signature: 'a' })
    await flush()
    expect(read).toHaveBeenCalledTimes(1)
  })

  it('reads again when the session signature changes', async () => {
    const { result, rerender } = mount()
    await flush()
    read.mockResolvedValue(answer([11, 12, 13], false))

    rerender({ project: 'p', signature: 'b' })
    await flush()

    expect(read).toHaveBeenCalledTimes(2)
    expect(result.current.views).toHaveLength(3)
    expect(result.current.complete).toBe(false)
  })

  it('reads again when refetch is called, and refetch keeps its identity', async () => {
    const { result } = mount()
    await flush()
    const refetch = result.current.refetch

    act(() => refetch())
    await flush()

    expect(read).toHaveBeenCalledTimes(2)
    expect(result.current.refetch).toBe(refetch)
  })

  it('does not follow the findings revision: part views hold no findings', async () => {
    mount()
    await flush()

    await bumpLive(findingsLiveKey('p'))

    expect(read).toHaveBeenCalledTimes(1)
  })

  it('reads nothing with no project or while the workspace may not fetch', async () => {
    const none = mount(null)
    await flush()
    act(() => useAuthStore.setState({ status: 'unauthenticated', user: null }))
    const gated = mount('p')
    await flush()

    expect(read).not.toHaveBeenCalled()
    expect(none.result.current).toMatchObject({ views: [], loaded: false, failed: false })
    expect(gated.result.current).toMatchObject({ views: [], loaded: false, failed: false })
  })
})

describe('a failed read and a change of scope', () => {
  it('reports failed and keeps the last rows, then recovers', async () => {
    const { result } = mount()
    await flush()
    read.mockRejectedValueOnce(new Error('unreachable'))

    act(() => result.current.refetch())
    await flush()
    expect(result.current).toMatchObject({
      views: [view(11), view(12)],
      loaded: true,
      failed: true
    })

    act(() => result.current.refetch())
    await flush()
    expect(result.current).toMatchObject({
      views: [view(11), view(12)],
      loaded: true,
      failed: false
    })
  })

  it('reports failed with no rows when the first read fails', async () => {
    read.mockRejectedValue(new Error('unreachable'))
    const { result } = mount()
    await flush()

    expect(result.current).toMatchObject({ views: [], loaded: false, failed: true })
  })

  it('drops the rows on a project switch', async () => {
    const { result, rerender } = mount()
    await flush()
    let finish!: (value: PartViews) => void
    read.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve
        })
    )

    rerender({ project: 'q', signature: 'a' })
    expect(result.current).toMatchObject({ views: [], loaded: false, failed: false })
    expect(read).toHaveBeenLastCalledWith('q')

    await act(async () => finish(answer([21])))
    expect(result.current.views).toEqual([view(21)])
  })

  it('discards a read that a newer one or another account outlived', async () => {
    const finish: ((value: PartViews) => void)[] = []
    read.mockImplementation(
      () =>
        new Promise((resolve) => {
          finish.push(resolve)
        })
    )
    const { result, rerender } = mount()
    rerender({ project: 'p', signature: 'b' })
    await act(async () => {
      finish[1](answer([31]))
      finish[0](answer([30]))
    })
    expect(result.current.views).toEqual([view(31)])

    await act(async () => useAuthStore.setState({ user: { email: 'ben@example.test' } }))
    expect(result.current.views).toEqual([])
    await act(async () => {
      useAuthStore.setState({ user: { email: 'cat@example.test' } })
      finish[2](answer([32]))
    })
    expect(result.current.views).toEqual([])
  })
})

describe('partViewsSignature', () => {
  it('changes with the ids, the status and the part ids of the sessions, and nothing else', () => {
    const base = [session(1, { part_ids: [uuid(11)] }), session(2)]
    const same = [
      session(2, { label: 'renamed' }),
      session(1, { part_ids: [uuid(11)], counts: { ingested: 9, unresolved: 0 } })
    ]

    expect(partViewsSignature(same)).toBe(partViewsSignature(base))
    expect(partViewsSignature(null)).toBe(partViewsSignature([]))
    for (const changed of [
      [base[0]],
      [session(1, { part_ids: [uuid(11)], status: 'ended' }), base[1]],
      [session(1, { part_ids: [uuid(11), uuid(12)] }), base[1]],
      [...base, session(3)]
    ])
      expect(partViewsSignature(changed)).not.toBe(partViewsSignature(base))
  })
})
