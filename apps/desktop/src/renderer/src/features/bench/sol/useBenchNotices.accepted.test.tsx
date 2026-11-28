// SOLUSDEV-330 P2 fixes round 4 (entry 401): the hook learns from `sendBenchNotice` whether the
// server accepted a notice, and only then holds back the notices of its event and key, for the
// server's window counted from the moment the notice was sent (live-bench.md Appendix D).
import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchNoticeEvent } from '@solus/shared-types'
import { useSolSidebarStore } from '../../sol/sidebar/solSidebarStore'
import { useSolChat, type SolChat } from '../../sol/useSolChat'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { useBenchLayoutStore } from '../layout/benchLayoutStore'
import { BENCH_NOTICE_FINDING_DEBOUNCE_MS } from './benchNoticePlanner'
import { useBenchNotices, type BenchNoticeInputs } from './useBenchNotices'

vi.mock('../../sol/useSolChat', () => ({ useSolChat: vi.fn() }))

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = uuid(9000)
const A = uuid(70)
const B = uuid(71)
const C = uuid(72)

const sidebar = useSolSidebarStore
const focus = useBenchFindingFocusStore
type Wanted = () => boolean
const sendBenchNotice =
  vi.fn<(event: BenchNoticeEvent, ref: string, stillWanted?: Wanted) => Promise<boolean>>()
const told = (): string[] => sendBenchNotice.mock.calls.map(([, ref]) => ref)

type Findings = BenchNoticeInputs['findings']
const warnings = (...ids: string[]): Findings =>
  ids.map((id) => ({ id, severity: 'warning', subjects: [], robot_id: null }))

/** A settled bench whose findings the test sets; each listed finding is tagged at once. */
function mount(): { show: (findings: Findings) => void } {
  sidebar.getState().setOpen(true)
  const view = renderHook(
    (props: { findings: Findings }) => {
      const model = useBenchLayoutStore((s) => s.model)
      useBenchNotices(PROJECT, {
        model,
        sidebarOpen: useSolSidebarStore((s) => s.open),
        events: { stopped: null, opened: null },
        findingsSettled: true,
        ...props
      })
    },
    { initialProps: { findings: [] as Findings } }
  )
  const show = (findings: Findings): void => {
    view.rerender({ findings })
    act(() => focus.getState().setFindings(findings.map(({ id }, at) => ({ id, at }))))
  }
  return { show }
}

const pass = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })

/** A send that waits behind a live turn until the test lets its turn come. */
function heldSend(): { turnComes: (accepted: boolean) => Promise<void> } {
  let settle: (accepted: boolean) => void = () => {}
  let check: Wanted = () => false
  sendBenchNotice.mockImplementationOnce((_event, _ref, stillWanted) => {
    check = stillWanted ?? (() => true)
    return new Promise((resolve) => (settle = resolve))
  })
  return {
    turnComes: (accepted) =>
      act(async () => {
        settle(check() && accepted)
        await Promise.resolve()
      })
  }
}

beforeEach(() => {
  vi.useFakeTimers()
  localStorage.clear()
  useBenchLayoutStore.getState().open({ email: null, projectId: 'reset' })
  useBenchLayoutStore.getState().open({ email: 'ana@example.test', projectId: PROJECT })
  sidebar.getState().reset()
  focus.getState().resetScope()
  sendBenchNotice.mockReset().mockResolvedValue(true)
  vi.mocked(useSolChat)
    .mockReset()
    .mockReturnValue({ sendBenchNotice } as unknown as SolChat)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useBenchNotices: the window is claimed when the server accepts (entry 401)', () => {
  it('sends the next finding of the key when the one before was not accepted', async () => {
    sendBenchNotice.mockResolvedValueOnce(false)
    const bench = mount()
    await pass(0)
    bench.show(warnings(A))
    await pass(3000)
    bench.show(warnings(A, B))
    await pass(0)
    expect(told()).toEqual([A, B])
  })

  it('keeps a finding of the key waiting while one is in flight, then counts it as told', async () => {
    const flight = heldSend()
    const bench = mount()
    await pass(0)
    bench.show(warnings(A))
    await pass(1000)
    bench.show(warnings(A, B))
    await pass(1000)
    expect(told()).toEqual([A])
    await flight.turnComes(true)
    await pass(60_000)
    expect(told()).toEqual([A])
  })

  it('sends the finding that waited when the one in flight is dropped at its turn', async () => {
    const flight = heldSend()
    const bench = mount()
    await pass(0)
    bench.show(warnings(A))
    await pass(1000)
    bench.show(warnings(A, B))
    await flight.turnComes(false)
    await pass(0)
    expect(told()).toEqual([A, B])
  })

  it('counts the server window from the time the notice was sent, not from when it was planned', async () => {
    const flight = heldSend()
    const bench = mount()
    await pass(0)
    bench.show(warnings(A))
    // A waits 10 s behind a live turn before its request goes and is accepted.
    await pass(10_000)
    await flight.turnComes(true)
    await pass(9000)
    bench.show(warnings(A, B))
    await pass(0)
    expect(told()).toEqual([A])
    await pass(BENCH_NOTICE_FINDING_DEBOUNCE_MS - 9000)
    bench.show(warnings(A, B, C))
    await pass(0)
    expect(told()).toEqual([A, C])
  })
})
