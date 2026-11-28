// SOLUSDEV-330 P2 fixes R7 (entry 701): a part joins the bench while the screen still serves a
// findings read issued before the join (the robot's read, kept from before the bench was emptied).
// That read is not the part's first: what the read the add issued brings open on the part is its
// starting state, and only a finding first seen after that read is news (live-bench.md Appendix D).
import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchNoticeEvent } from '@solus/shared-types'
import { useSolSidebarStore } from '../../sol/sidebar/solSidebarStore'
import { useSolChat, type SolChat } from '../../sol/useSolChat'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { benchClockNow } from '../findings/useRobotFindings'
import { useBenchLayoutStore } from '../layout/benchLayoutStore'
import { BENCH_NOTICE_QUIET_MS } from './benchNoticePlanner'
import { useBenchNotices, type BenchNoticeInputs } from './useBenchNotices'

vi.mock('../../sol/useSolChat', () => ({ useSolChat: vi.fn() }))

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = uuid(9000)
const ROBOT = uuid(1)
const SERVO1 = uuid(2)
const SERVO3 = uuid(3)
const OPEN = [uuid(70), uuid(71), uuid(72)]
const LATER = uuid(73)

const layout = useBenchLayoutStore
const focus = useBenchFindingFocusStore
const sendBenchNotice =
  vi.fn<(event: BenchNoticeEvent, ref: string, stillWanted?: () => boolean) => Promise<boolean>>()
const told = (): [string, string][] =>
  sendBenchNotice.mock.calls.map(([event, ref]) => [event, ref])

type Given = Pick<BenchNoticeInputs, 'findings' | 'parts' | 'findingsIssuedAt'>
const servo = (partId: string): NonNullable<Given['parts']>[number] => ({
  partId,
  view: { root_id: ROBOT }
})
const onServo3 = (id: string): Given['findings'][number] => ({
  id,
  severity: 'critical',
  subjects: [SERVO3],
  robot_id: ROBOT
})

function mount(given: Given): { rerender: (next: Given) => void } {
  return renderHook(
    (props: Given) => {
      const model = useBenchLayoutStore((s) => s.model)
      const sidebarOpen = useSolSidebarStore((s) => s.open)
      useBenchNotices(PROJECT, {
        model,
        sidebarOpen,
        events: { stopped: null, opened: null },
        findingsSettled: true,
        ...props
      })
    },
    { initialProps: given }
  )
}

const pass = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
const tag = (ids: string[]): void =>
  act(() => focus.getState().setFindings(ids.map((id, at) => ({ id, at }))))

beforeEach(() => {
  vi.useFakeTimers()
  localStorage.clear()
  layout.getState().open({ email: null, projectId: 'reset' })
  layout.getState().open({ email: 'ana@example.test', projectId: PROJECT })
  useSolSidebarStore.getState().reset()
  useSolSidebarStore.getState().setOpen(true)
  focus.getState().resetScope()
  sendBenchNotice.mockReset().mockResolvedValue(true)
  vi.mocked(useSolChat)
    .mockReset()
    .mockReturnValue({ sendBenchNotice } as unknown as SolChat)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useBenchNotices: a part that joins while an older read is served', () => {
  it('tells no finding open on it when the read issued after its join lands', async () => {
    act(() => layout.getState().addItems([{ id: SERVO1, kind: 'part' }], 'menu'))
    const held = benchClockNow()
    const view = mount({ findings: [], parts: [servo(SERVO1)], findingsIssuedAt: held })
    await pass(60_000)
    sendBenchNotice.mockClear()

    // The bench is emptied; servo 3 is then added alone, and the held read is served at once.
    act(() => layout.getState().removeItem(SERVO1))
    view.rerender({ findings: [], parts: [], findingsIssuedAt: null })
    act(() => layout.getState().addItems([{ id: SERVO3, kind: 'part' }], 'menu'))
    view.rerender({ findings: [], parts: [servo(SERVO3)], findingsIssuedAt: held })
    // The read the add issued lands with three findings open on servo 3.
    const fresh = benchClockNow()
    const three = OPEN.map(onServo3)
    view.rerender({ findings: three, parts: [servo(SERVO3)], findingsIssuedAt: fresh })
    tag(OPEN)
    await pass(60_000)
    expect(told()).toEqual([['added', SERVO3]])

    // A finding first seen in a later read is news, told once.
    const later = [...three, onServo3(LATER)]
    view.rerender({ findings: later, parts: [servo(SERVO3)], findingsIssuedAt: benchClockNow() })
    tag([...OPEN, LATER])
    await pass(BENCH_NOTICE_QUIET_MS)
    await pass(60_000)
    expect(told()).toEqual([
      ['added', SERVO3],
      ['finding', LATER]
    ])
  })
})
