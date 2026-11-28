// SOLUSDEV-330 P2-10: the bench's one checks read per live session (live-bench.md Appendix B, "Checks").
import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import { fetchSessionChecks, type PartCheck, type SessionChecks } from './benchChecksApi'
import { useBenchChecks } from './useBenchChecks'

vi.mock('./benchChecksApi', () => ({ fetchSessionChecks: vi.fn() }))
const read = vi.mocked(fetchSessionChecks)

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const S1 = uuid(101)
const S2 = uuid(102)
const session = (id: string, status: BenchSession['status'] = 'active'): BenchSession =>
  ({ id, status, device_ids: [] }) as unknown as BenchSession
const part = (n: number): PartCheck => ({
  part_id: uuid(n),
  root_id: uuid(1),
  channels: [],
  references: [],
  unmet: [],
  dropped: { off_unit: [], future: [] },
  rules_skipped: 0,
  truncated: false
})
const checks = (sessionId: string, parts: number[], assessed = true): SessionChecks => ({
  session_id: sessionId,
  parts: parts.map(part),
  assessed_at: assessed ? '2026-11-18T10:00:01Z' : null,
  truncated: false
})
const flush = (): Promise<void> => act(async () => {})
const mount = (
  sessions: BenchSession[] | null,
  project: string | null = 'p'
): ReturnType<
  typeof renderHook<ReturnType<typeof useBenchChecks>, { sessions: BenchSession[] | null }>
> =>
  renderHook(({ sessions: list }) => useBenchChecks(project, list), {
    initialProps: { sessions }
  })

beforeEach(() => {
  vi.clearAllMocks()
  useAuthStore.setState({ status: 'authenticated', user: { email: 'ana@example.test' } })
  read.mockImplementation(async (_project, id) => checks(id, id === S1 ? [11, 12] : [21]))
})

describe('useBenchChecks', () => {
  it('reads once per live session per session poll, never per part or per render', async () => {
    const sessions = [session(S1), session(S2), session(uuid(103), 'ended')]
    const { rerender } = mount(sessions)
    await flush()

    expect(read.mock.calls).toEqual([
      ['p', S1],
      ['p', S2]
    ])

    rerender({ sessions })
    rerender({ sessions })
    await flush()
    expect(read).toHaveBeenCalledTimes(2)

    rerender({ sessions: [...sessions] })
    await flush()
    expect(read).toHaveBeenCalledTimes(4)
  })

  it('maps each session to its checks and each part to its check', async () => {
    const { result } = mount([session(S1), session(S2)])
    await flush()

    expect([...result.current.bySession.keys()]).toEqual([S1, S2])
    expect(result.current.bySession.get(S1)).toEqual(checks(S1, [11, 12]))
    expect([...result.current.byPart.keys()]).toEqual([uuid(11), uuid(12), uuid(21)])
    expect(result.current.byPart.get(uuid(21))).toEqual(part(21))
  })

  it('is not assessed until a session has an assessed_at', async () => {
    read.mockImplementation(async (_project, id) => checks(id, [], false))
    const { result, rerender } = mount([session(S1)])
    expect(result.current.assessed).toBe(false)
    await flush()
    expect(result.current.assessed).toBe(false)
    expect(result.current.bySession.size).toBe(1)

    read.mockImplementation(async (_project, id) => checks(id, [11]))
    rerender({ sessions: [session(S1)] })
    await flush()
    expect(result.current.assessed).toBe(true)
  })
})

describe('a failed read and an ended session', () => {
  it('keeps the last value of a session whose read fails', async () => {
    const { result, rerender } = mount([session(S1), session(S2)])
    await flush()

    read.mockImplementation(async (_project, id) => {
      if (id === S1) throw new Error('unreachable')
      return checks(id, [22])
    })
    rerender({ sessions: [session(S1), session(S2)] })
    await flush()

    expect(result.current.bySession.get(S1)).toEqual(checks(S1, [11, 12]))
    expect([...result.current.byPart.keys()]).toEqual([uuid(11), uuid(12), uuid(22)])
    expect(result.current.assessed).toBe(true)
  })

  it('has nothing for a session whose first read fails', async () => {
    read.mockRejectedValue(new Error('unreachable'))
    const { result } = mount([session(S1)])
    await flush()

    expect(result.current.bySession.size).toBe(0)
    expect(result.current.byPart.size).toBe(0)
    expect(result.current.assessed).toBe(false)
  })

  it('says the read failed for a session that holds no value and whose read keeps failing', async () => {
    read.mockRejectedValue(new Error('unreachable'))
    const { result, rerender } = mount([session(S1)])
    await flush()
    expect(result.current).toMatchObject({ assessed: false, failed: true })

    read.mockImplementation(async (_project, id) => checks(id, [11]))
    rerender({ sessions: [session(S1)] })
    await flush()
    expect(result.current).toMatchObject({ assessed: true, failed: false })

    read.mockRejectedValue(new Error('unreachable'))
    rerender({ sessions: [session(S1)] })
    await flush()
    expect(result.current).toMatchObject({ assessed: true, failed: false })
    expect(result.current.bySession.get(S1)).toEqual(checks(S1, [11]))
  })

  it('has not failed before a read, with no project, and once the failing session left', async () => {
    read.mockRejectedValue(new Error('unreachable'))
    const { result, rerender } = mount([session(S1)])
    expect(result.current.failed).toBe(false)
    await flush()
    expect(result.current.failed).toBe(true)

    rerender({ sessions: [session(S1, 'ended')] })
    await flush()
    expect(result.current.failed).toBe(false)
    expect(mount([session(S1)], null).result.current.failed).toBe(false)
  })
})

describe("useBenchChecks: the bench's own sessions, and an ended one", () => {
  it("speaks of the bench's own sessions only: a failed read of another session is not failed", async () => {
    read.mockImplementation(async (_project, id) => {
      if (id === S2) throw new Error('ended between the list read and the checks read')
      return checks(id, [], false)
    })
    const sessions = [session(S1), session(S2)]
    const { result, rerender } = renderHook(({ bench }) => useBenchChecks('p', sessions, bench), {
      initialProps: { bench: [session(S1)] }
    })
    await flush()
    expect(result.current).toMatchObject({ assessed: false, failed: false })

    rerender({ bench: [session(S2)] })
    expect(result.current.failed).toBe(true)
  })

  it("says failed when the bench's own session holds no value and its read failed", async () => {
    read.mockImplementation(async (_project, id) => {
      if (id === S1) throw new Error('unreachable')
      return checks(id, [21])
    })
    const sessions = [session(S1), session(S2)]
    const { result } = renderHook(() => useBenchChecks('p', sessions, [session(S1)]))
    await flush()

    expect(result.current.failed).toBe(true)
    expect(result.current.byPart.has(uuid(21))).toBe(true)
  })

  it('drops an ended session and a session that left the list', async () => {
    const { result, rerender } = mount([session(S1), session(S2)])
    await flush()

    rerender({ sessions: [session(S1, 'ended')] })
    await flush()

    expect(result.current.bySession.size).toBe(0)
    expect(result.current.byPart.size).toBe(0)
    expect(read).toHaveBeenCalledTimes(2)
  })
})

describe('the cycle and the scope of useBenchChecks', () => {
  it('runs one cycle at a time, then once more with the newest sessions', async () => {
    let finish!: (value: SessionChecks) => void
    read.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve
        })
    )
    const { result, rerender } = mount([session(S1)])
    await flush()
    rerender({ sessions: [session(S1)] })
    rerender({ sessions: [session(S1), session(S2)] })
    await flush()
    expect(read).toHaveBeenCalledTimes(1)

    await act(async () => finish(checks(S1, [11])))

    expect(read.mock.calls.slice(1)).toEqual([
      ['p', S1],
      ['p', S2]
    ])
    expect([...result.current.bySession.keys()]).toEqual([S1, S2])
  })

  it('reads nothing with no project or no sessions', async () => {
    const none = mount(null)
    const noProject = mount([session(S1)], null)
    await flush()

    expect(read).not.toHaveBeenCalled()
    expect(none.result.current.bySession.size).toBe(0)
    expect(noProject.result.current.assessed).toBe(false)
  })

  it("never shows the previous account's checks", async () => {
    let finish!: (value: SessionChecks) => void
    const { result } = mount([session(S1)])
    await flush()
    expect(result.current.byPart.size).toBe(2)

    read.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve
        })
    )
    await act(async () => useAuthStore.setState({ user: { email: 'ben@example.test' } }))
    expect(result.current.byPart.size).toBe(0)

    await act(async () => {
      useAuthStore.setState({ user: { email: 'cat@example.test' } })
      finish(checks(S1, [99]))
    })
    expect(result.current.byPart.has(uuid(99))).toBe(false)
  })
})
