// SOLUSDEV-330 P5b round 2, R5 ruling 1 (live pass 6 D15, decision 35): the bench's last good list
// survives the bench screen. A mount of `useBenchSessionRead` in the same scope (generation,
// project, account) starts from it, with the time it was read; it is marked stale by the
// unchanged rule, counted from this mount's first read; a 401, 403 or 404, another project and
// another account drop it. The Workspace widget's read neither starts from it nor writes it.
import { act, renderHook, type RenderHookResult } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as resources from '../../lib/api/resources'
import { ApiError } from '../../lib/api/envelope.types'
import { useAuthStore } from '../../store/authStore'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { workspaceSessionGeneration } from '../graph/workspaceSession'
import {
  keptBenchList,
  useBenchSessionListStore,
  type BenchListScope
} from './data/benchSessionListStore'
import {
  ACTIVE_SESSIONS_POLL_MS,
  SESSION_LIST_STALE_AFTER_MS,
  useActiveBenchSessions,
  useBenchSessionRead,
  type BenchSessionRead
} from './useActiveBenchSessions'

vi.mock('../../lib/api/resources', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/api/resources')>()
  return { ...actual, listBenchSessions: vi.fn() }
})
const klRead = vi.mocked(resources.listBenchSessions)

const KL_T0 = Date.parse('2026-11-22T10:00:00Z')
/** Off the page this long before the return. */
const KL_AWAY_MS = 25_000
const klListed = (id: string): resources.BenchSession[] => [{ id } as resources.BenchSession]
const klTick = async (ms: number): Promise<void> => {
  await act(() => vi.advanceTimersByTimeAsync(ms))
}
type KlProps = { projectId: string }
const klMount = (projectId = 'p1'): RenderHookResult<BenchSessionRead, KlProps> =>
  renderHook((props: KlProps) => useBenchSessionRead(props.projectId, true), {
    initialProps: { projectId }
  })
/** Every read from now on hangs (it is never answered). */
const klHangs = (): void => {
  klRead.mockImplementation(() => new Promise<resources.BenchSession[]>(() => undefined))
}

/** A visit whose read answered `good` at T0, then a leave and KL_AWAY_MS off the page. */
async function klVisitedAndLeft(): Promise<void> {
  klRead.mockResolvedValueOnce(klListed('good'))
  const visit = klMount()
  await klTick(0)
  expect(visit.result.current.sessions).toEqual(klListed('good'))
  visit.unmount()
  vi.setSystemTime(KL_T0 + KL_AWAY_MS)
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.useFakeTimers()
  vi.setSystemTime(KL_T0)
  useWorkspaceStore.getState().reset()
  useWorkspaceStore.setState({ linked: true })
  useAuthStore.setState({ status: 'authenticated', user: { email: 'a@example.test' } })
  useBenchSessionListStore.getState().drop()
  klRead.mockResolvedValue([])
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useBenchSessionRead: a return to the page starts from the kept list', () => {
  it('shows the kept list at once, then stale with its own read time when the read fails', async () => {
    await klVisitedAndLeft()
    klRead.mockRejectedValueOnce(new TypeError('Failed to fetch'))

    const { result } = klMount()
    expect(result.current).toEqual({
      sessions: klListed('good'),
      readAt: KL_T0,
      failed: false,
      stale: false,
      readHere: false
    })
    await klTick(0)
    expect(result.current).toEqual({
      sessions: klListed('good'),
      readAt: KL_T0,
      failed: true,
      stale: true,
      readHere: false
    })
  })

  it('shows no stale line while its first read is in flight, until the stale time of this mount', async () => {
    await klVisitedAndLeft()
    klHangs()

    const { result } = klMount()
    await klTick(SESSION_LIST_STALE_AFTER_MS - 1)
    expect(result.current).toMatchObject({ sessions: klListed('good'), stale: false })

    await klTick(1)
    expect(result.current).toEqual({
      sessions: klListed('good'),
      readAt: KL_T0,
      failed: false,
      stale: true,
      readHere: false
    })
  })

  it('the next good read replaces it, and a later return starts from that one', async () => {
    await klVisitedAndLeft()
    klRead.mockResolvedValueOnce(klListed('newer'))
    const second = klMount()
    await klTick(0)
    expect(second.result.current).toMatchObject({
      sessions: klListed('newer'),
      readAt: KL_T0 + KL_AWAY_MS
    })
    second.unmount()

    klHangs()
    const third = klMount()
    expect(third.result.current.sessions).toEqual(klListed('newer'))
  })

  it('keeps it through a StrictMode double mount', async () => {
    await klVisitedAndLeft()
    klHangs()

    const { result } = renderHook(() => useBenchSessionRead('p1', true), { reactStrictMode: true })
    await klTick(0)
    expect(result.current).toMatchObject({ sessions: klListed('good'), stale: false })
  })
})

describe('useBenchSessionRead: what a return does not start from', () => {
  it.each([401, 403, 404])('nothing after a %s', async (status) => {
    klRead.mockResolvedValueOnce(klListed('good'))
    const visit = klMount()
    await klTick(0)
    klRead.mockRejectedValueOnce(new ApiError(status, 'refused', 'no'))
    await klTick(ACTIVE_SESSIONS_POLL_MS)
    visit.unmount()

    klHangs()
    const { result } = klMount()
    expect(result.current).toEqual({
      sessions: null,
      readAt: null,
      failed: false,
      stale: false,
      readHere: false
    })
  })

  it('nothing in another project, read by the same account', async () => {
    await klVisitedAndLeft()
    klHangs()
    const { result } = klMount('p2')
    expect(result.current.sessions).toBeNull()
  })

  it('nothing after a switch to another project and back', async () => {
    await klVisitedAndLeft()
    act(() => useWorkspaceStore.setState({ project: { id: 'p2', name: 'B' } }))
    act(() => useWorkspaceStore.setState({ project: { id: 'p1', name: 'A' } }))
    klHangs()
    const { result } = klMount()
    expect(result.current.sessions).toBeNull()
  })

  it('nothing for another account', async () => {
    await klVisitedAndLeft()
    act(() => useAuthStore.setState({ user: { email: 'b@example.test' } }))
    klHangs()
    const { result } = klMount()
    expect(result.current.sessions).toBeNull()
  })

  it('nothing after a change of the sign-in status', async () => {
    await klVisitedAndLeft()
    act(() => useAuthStore.setState({ status: 'loading' }))
    act(() => useAuthStore.setState({ status: 'authenticated' }))
    klHangs()
    const { result } = klMount()
    expect(result.current.sessions).toBeNull()
  })

  // Round 3, R6 ruling 4 (finding #8): the poll's own switched-off branch drops it, with the
  // bench still mounted and nothing of the sign-in or the project changed.
  it('nothing after the read was switched off while the bench was mounted', async () => {
    klRead.mockResolvedValueOnce(klListed('good'))
    const visit = renderHook((props: { on: boolean }) => useBenchSessionRead('p1', props.on), {
      initialProps: { on: true }
    })
    await klTick(0)
    expect(useBenchSessionListStore.getState().kept?.sessions).toEqual(klListed('good'))

    visit.rerender({ on: false })
    expect(useBenchSessionListStore.getState().kept).toBeNull()
    visit.unmount()

    klHangs()
    const { result } = klMount()
    expect(result.current.sessions).toBeNull()
    expect(useBenchSessionListStore.getState().kept).toBeNull()
  })
})

// Round 3, R6 ruling 1 (findings #4, #5): a list taken from the store is shown, but it is not a
// read of this mount. `readHere` says whether a good read answered in this mount.
describe('useBenchSessionRead: whether a good read answered in this mount', () => {
  it('is false over the kept list until the first good read of the mount answers', async () => {
    await klVisitedAndLeft()
    let answer: (sessions: resources.BenchSession[]) => void = () => undefined
    klRead.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))

    const { result } = klMount()
    await klTick(0)
    expect(result.current).toMatchObject({ sessions: klListed('good'), readHere: false })

    await act(async () => answer(klListed('newer')))
    expect(result.current).toMatchObject({ sessions: klListed('newer'), readHere: true })
  })

  it('stays true through a failure that can pass, and is false again after a refusal', async () => {
    klRead.mockResolvedValueOnce(klListed('good'))
    const { result } = klMount()
    await klTick(0)
    expect(result.current.readHere).toBe(true)

    klRead.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    await klTick(ACTIVE_SESSIONS_POLL_MS)
    expect(result.current).toMatchObject({ stale: true, readHere: true })

    klRead.mockRejectedValueOnce(new ApiError(403, 'forbidden', 'no'))
    await klTick(ACTIVE_SESSIONS_POLL_MS)
    expect(result.current).toMatchObject({ sessions: null, readHere: false })
  })

  it('is false before any answer with no kept list', () => {
    klHangs()
    const { result } = klMount()
    expect(result.current.readHere).toBe(false)
  })
})

// Round 3, R6 ruling 3 (finding #7): the bench writes the store only when it has something newer
// of its own: never the list it started from, never an older list over a newer one, and a drop
// only on the move into a refusal for good.
const klScope = (): BenchListScope => ({
  generation: workspaceSessionGeneration(),
  projectId: 'p1',
  email: 'a@example.test'
})

describe('useBenchSessionRead: the store is written only with something newer', () => {
  it('does not write its kept list over a newer list of the away watch when the read hangs', async () => {
    await klVisitedAndLeft()
    klHangs()
    klMount()
    await klTick(0)
    act(() =>
      useBenchSessionListStore.getState().keepAnswer(klScope(), klListed('away'), KL_T0 + 30_000)
    )

    await klTick(SESSION_LIST_STALE_AFTER_MS + 1)
    expect(keptBenchList(klScope())).toMatchObject({
      sessions: klListed('away'),
      readAt: KL_T0 + 30_000
    })
  })

  it('does not bring back a list the away watch dropped, on a failure that can pass', async () => {
    await klVisitedAndLeft()
    let fail: (error: unknown) => void = () => undefined
    klHangs()
    klRead.mockReturnValueOnce(new Promise((_, reject) => (fail = reject)))
    const { result } = klMount()
    await klTick(0)
    act(() => useBenchSessionListStore.getState().drop())

    await act(async () => fail(new TypeError('Failed to fetch')))
    expect(result.current).toMatchObject({ sessions: klListed('good'), stale: true })
    expect(useBenchSessionListStore.getState().kept).toBeNull()
    await klTick(SESSION_LIST_STALE_AFTER_MS + 1)
    expect(useBenchSessionListStore.getState().kept).toBeNull()
  })

  it('does not write an older answer of its own over a newer list in the store', async () => {
    await klVisitedAndLeft()
    let answer: (sessions: resources.BenchSession[]) => void = () => undefined
    klRead.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))
    klMount()
    await klTick(0)
    // The away watch's read answered later than this mount's will, by this machine's clock.
    act(() =>
      useBenchSessionListStore.getState().keepAnswer(klScope(), klListed('away'), Date.now() + 1)
    )

    await act(async () => answer(klListed('bench')))
    expect(keptBenchList(klScope())?.sessions).toEqual(klListed('away'))
  })

  it('drops once on a refusal for good, and keeps a newer list written after that drop', async () => {
    klRead.mockResolvedValueOnce(klListed('good'))
    klMount()
    await klTick(0)
    klRead.mockRejectedValue(new ApiError(404, 'not_found', 'no'))
    await klTick(ACTIVE_SESSIONS_POLL_MS)
    expect(useBenchSessionListStore.getState().kept).toBeNull()

    act(() =>
      useBenchSessionListStore.getState().keepAnswer(klScope(), klListed('away'), Date.now())
    )
    await klTick(ACTIVE_SESSIONS_POLL_MS)
    expect(keptBenchList(klScope())?.sessions).toEqual(klListed('away'))
  })
})

// Round 4, R8 ruling 1 (finding #1): a mount with no kept list whose first read fails in a way
// that can pass holds nothing, failed, but not refused: the away watch's list stays in the store.
// Only a refusal for good drops it.
describe('useBenchSessionRead: a first read that fails on a mount with no kept list', () => {
  it.each([
    ['a network error', new TypeError('Failed to fetch')],
    ['a 503', new ApiError(503, 'unavailable', 'later')]
  ])(
    'keeps the away watch list when the first read of a mount with none fails with %s',
    async (_, error) => {
      let fail: (reason: unknown) => void = () => undefined
      klHangs()
      klRead.mockReturnValueOnce(new Promise((_, reject) => (fail = reject)))
      const { result } = klMount()
      await klTick(0)
      expect(result.current.sessions).toBeNull()
      act(() =>
        useBenchSessionListStore.getState().keepAnswer(klScope(), klListed('away'), Date.now())
      )

      await act(async () => fail(error))
      expect(result.current).toMatchObject({ sessions: null, failed: true })
      expect(keptBenchList(klScope())?.sessions).toEqual(klListed('away'))
      await klTick(SESSION_LIST_STALE_AFTER_MS + 1)
      expect(keptBenchList(klScope())?.sessions).toEqual(klListed('away'))
    }
  )

  it.each([401, 403, 404])(
    'drops the away watch list when the first read of a mount with none is refused with %s',
    async (status) => {
      let fail: (reason: unknown) => void = () => undefined
      klHangs()
      klRead.mockReturnValueOnce(new Promise((_, reject) => (fail = reject)))
      klMount()
      await klTick(0)
      act(() =>
        useBenchSessionListStore.getState().keepAnswer(klScope(), klListed('away'), Date.now())
      )

      await act(async () => fail(new ApiError(status, 'refused', 'no')))
      expect(useBenchSessionListStore.getState().kept).toBeNull()
    }
  )
})

describe('useActiveBenchSessions: the widget keeps nothing across mounts', () => {
  it('neither starts from the kept list nor writes it', async () => {
    await klVisitedAndLeft()
    klRead.mockResolvedValueOnce(klListed('widget'))
    const widget = renderHook(() => useActiveBenchSessions('p1', true))
    expect(widget.result.current).toBeNull()
    await klTick(0)
    expect(widget.result.current).toEqual(klListed('widget'))
    widget.unmount()

    expect(useBenchSessionListStore.getState().kept?.sessions).toEqual(klListed('good'))
  })
})
