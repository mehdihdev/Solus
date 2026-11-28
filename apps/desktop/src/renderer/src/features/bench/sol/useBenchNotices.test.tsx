// SOLUSDEV-330 P2-19 — the bench tells SOL (live-bench.md Appendix D): the hook owns the timers
// and the one flight, the planner decides. Sends go through the bench chat's `sendBenchNotice`
// only; a notice the server declines leaves nothing behind.
import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchNoticeEvent } from '@solus/shared-types'
import { useSolSidebarStore } from '../../sol/sidebar/solSidebarStore'
import { reportSidebarToggled } from '../../sol/sidebar/sidebarEvents'
import { useSolChat, type SolChat } from '../../sol/useSolChat'
import type { BenchLayoutV1 } from '../benchScreen.types'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { benchLayoutKey, useBenchLayoutStore } from '../layout/benchLayoutStore'
import { BENCH_NOTICE_QUIET_MS } from './benchNoticePlanner'
import { useBenchNotices, type BenchNoticeInputs } from './useBenchNotices'

vi.mock('../../sol/useSolChat', () => ({ useSolChat: vi.fn() }))
vi.mock('../../sol/sidebar/sidebarEvents', () => ({ reportSidebarToggled: vi.fn() }))

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = uuid(9000)
const EMAIL = 'ana@example.test'
const ROBOT = uuid(1)
const ELBOW = uuid(2)
const WRIST = uuid(3)
const RUN = uuid(50)
const FINDING = uuid(70)

const layout = useBenchLayoutStore
const sidebar = useSolSidebarStore
const focus = useBenchFindingFocusStore
const sendBenchNotice = vi.fn<(event: BenchNoticeEvent, ref: string) => Promise<boolean>>()

type Given = Pick<BenchNoticeInputs, 'findings' | 'events' | 'starting'>
const QUIET: Given = { findings: [], events: { stopped: null, opened: null } }

/** The hook as the screen mounts it: the model and the sidebar flag come from their stores. */
function mount(
  given: Given = QUIET,
  projectId: string | null = PROJECT
): {
  rerender: (next: Given) => void
  unmount: () => void
} {
  return renderHook(
    (props: Given) => {
      const model = useBenchLayoutStore((s) => s.model)
      const sidebarOpen = useSolSidebarStore((s) => s.open)
      useBenchNotices(projectId, { model, sidebarOpen, ...props })
    },
    { initialProps: given }
  )
}

const pass = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
const addPart = (id: string): void => {
  act(() => {
    layout.getState().addItems([{ id, kind: 'part' }], 'menu')
  })
}

beforeEach(() => {
  vi.useFakeTimers()
  localStorage.clear()
  layout.getState().open({ email: null, projectId: 'reset' })
  layout.getState().open({ email: EMAIL, projectId: PROJECT })
  sidebar.getState().reset()
  vi.mocked(reportSidebarToggled).mockClear()
  focus.getState().resetScope()
  sendBenchNotice.mockReset().mockResolvedValue(true)
  // The check handed over with each notice is asserted in `useBenchNotices.firstRead.test.tsx`;
  // these cases look at the event and the id only.
  const chat = {
    sendBenchNotice: (event: BenchNoticeEvent, ref: string) => sendBenchNotice(event, ref)
  }
  vi.mocked(useSolChat)
    .mockReset()
    .mockReturnValue(chat as unknown as SolChat)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useBenchNotices', () => {
  it("sends through the bench chat's sendBenchNotice, after the quiet gap", async () => {
    sidebar.getState().setOpen(true)
    mount()
    addPart(ELBOW)
    await pass(BENCH_NOTICE_QUIET_MS - 1)
    expect(sendBenchNotice).not.toHaveBeenCalled()
    await pass(1)
    expect(sendBenchNotice).toHaveBeenCalledTimes(1)
    expect(sendBenchNotice).toHaveBeenCalledWith('added', ELBOW)
    expect(vi.mocked(useSolChat)).toHaveBeenCalledWith(PROJECT, 'bench')
    await pass(60_000)
    expect(sendBenchNotice).toHaveBeenCalledTimes(1)
  })

  it('makes one notice, for the robot, of a robot and parts added together', async () => {
    sidebar.getState().setOpen(true)
    mount()
    addPart(ELBOW)
    await pass(1000)
    act(() => {
      layout.getState().addItems(
        [
          { id: WRIST, kind: 'part' },
          { id: ROBOT, kind: 'robot' }
        ],
        'show'
      )
    })
    await pass(BENCH_NOTICE_QUIET_MS - 1)
    expect(sendBenchNotice).not.toHaveBeenCalled()
    await pass(60_000)
    expect(sendBenchNotice.mock.calls).toEqual([['added', ROBOT]])
  })

  it('opens the sidebar before the notice for the first add on an empty bench', async () => {
    const openWhenSent: boolean[] = []
    sendBenchNotice.mockImplementation(() => {
      openWhenSent.push(sidebar.getState().open)
      return Promise.resolve(true)
    })
    mount()
    addPart(ELBOW)
    await pass(BENCH_NOTICE_QUIET_MS)
    expect(sidebar.getState().open).toBe(true)
    expect(openWhenSent).toEqual([true])
    expect(sendBenchNotice).toHaveBeenCalledWith('added', ELBOW)
    expect(reportSidebarToggled).toHaveBeenCalledExactlyOnceWith('open', 'bench', 'button')
  })

  it('records no sidebar event when the sidebar was already open', async () => {
    sidebar.getState().setOpen(true)
    mount()
    addPart(ELBOW)
    await pass(BENCH_NOTICE_QUIET_MS)
    expect(sendBenchNotice).toHaveBeenCalledWith('added', ELBOW)
    expect(reportSidebarToggled).not.toHaveBeenCalled()
  })
})

describe('useBenchNotices — what it does not tell', () => {
  it('drops a later add while the sidebar is closed and leaves it closed', async () => {
    sidebar.getState().setOpen(true)
    mount()
    addPart(ELBOW)
    await pass(BENCH_NOTICE_QUIET_MS)
    act(() => sidebar.getState().setOpen(false))
    addPart(WRIST)
    await pass(BENCH_NOTICE_QUIET_MS)
    expect(sidebar.getState().open).toBe(false)
    act(() => sidebar.getState().setOpen(true))
    await pass(60_000)
    expect(sendBenchNotice.mock.calls).toEqual([['added', ELBOW]])
  })

  it('tells nothing about an item SOL added, and does not open the sidebar for it', async () => {
    mount()
    act(() => {
      layout.getState().addItems([{ id: ROBOT, kind: 'robot' }], 'sol')
    })
    await pass(60_000)
    expect(sendBenchNotice).not.toHaveBeenCalled()
    expect(sidebar.getState().open).toBe(false)
  })

  it('tells nothing about a bench restored from this computer', async () => {
    const stored: BenchLayoutV1 = {
      version: 1,
      items: [{ id: ELBOW, kind: 'part', via: 'menu', added_at: 5 }],
      picks: {},
      adopted: []
    }
    localStorage.setItem(benchLayoutKey(EMAIL, uuid(9001)) ?? '', JSON.stringify(stored))
    mount(QUIET, uuid(9001))
    // the screen opens the person's bench in an effect, after the first render
    act(() => layout.getState().open({ email: EMAIL, projectId: uuid(9001) }))
    expect(layout.getState().model.items).toHaveLength(1)
    await pass(60_000)
    expect(sendBenchNotice).not.toHaveBeenCalled()
    expect(sidebar.getState().open).toBe(false)
  })
})

describe('useBenchNotices — adds around the session start and the hand-off', () => {
  it('tells an add that arrives together with the restored bench (Show on Live Bench)', async () => {
    sidebar.getState().setOpen(true)
    const stored: BenchLayoutV1 = {
      version: 1,
      items: [{ id: ELBOW, kind: 'part', via: 'menu', added_at: 5 }],
      picks: {},
      adopted: []
    }
    localStorage.setItem(benchLayoutKey(EMAIL, uuid(9001)) ?? '', JSON.stringify(stored))
    mount(QUIET, uuid(9001))
    // one commit: the screen opens the person's bench and drains the shell's hand-off
    act(() => {
      layout.getState().open({ email: EMAIL, projectId: uuid(9001) })
      layout.getState().addItems([{ id: WRIST, kind: 'part' }], 'show')
    })
    await pass(BENCH_NOTICE_QUIET_MS)
    expect(sendBenchNotice.mock.calls).toEqual([['added', WRIST]])
  })

  it('opens the sidebar for a hand-off onto an empty bench on a first visit', async () => {
    mount(QUIET, uuid(9001))
    act(() => {
      layout.getState().open({ email: EMAIL, projectId: uuid(9001) })
      layout.getState().addItems([{ id: ROBOT, kind: 'robot' }], 'show')
    })
    await pass(BENCH_NOTICE_QUIET_MS)
    expect(sidebar.getState().open).toBe(true)
    expect(sendBenchNotice.mock.calls).toEqual([['added', ROBOT]])
  })

  it('waits for a running session start before the quiet gap', async () => {
    sidebar.getState().setOpen(true)
    const view = mount({ ...QUIET, starting: true })
    addPart(ELBOW)
    await pass(30_000)
    expect(sendBenchNotice).not.toHaveBeenCalled()
    view.rerender({ ...QUIET, starting: false })
    await pass(BENCH_NOTICE_QUIET_MS - 1)
    expect(sendBenchNotice).not.toHaveBeenCalled()
    await pass(1)
    expect(sendBenchNotice.mock.calls).toEqual([['added', ELBOW]])
  })

  it('tells nothing about an add that was taken off again before the gap ended', async () => {
    mount()
    addPart(ELBOW)
    await pass(1000)
    act(() => layout.getState().removeItem(ELBOW))
    await pass(60_000)
    expect(sendBenchNotice).not.toHaveBeenCalled()
    expect(sidebar.getState().open).toBe(false)
  })
})

describe('useBenchNotices — findings and recorded sessions', () => {
  it('tells a warning finding once it has its tag, with only the event and its id', async () => {
    sidebar.getState().setOpen(true)
    const view = mount()
    view.rerender({ ...QUIET, findings: [{ id: FINDING, severity: 'warning' }] })
    await pass(0)
    expect(sendBenchNotice).not.toHaveBeenCalled()
    act(() => focus.getState().setFindings([{ id: FINDING, at: 1 }]))
    await pass(0)
    expect(sendBenchNotice.mock.calls).toEqual([['finding', FINDING]])
    // a recording starts: the tags are given again, the finding is not told again
    act(() => focus.getState().resetScope())
    act(() => focus.getState().setFindings([{ id: FINDING, at: 1 }]))
    await pass(60_000)
    expect(sendBenchNotice).toHaveBeenCalledTimes(1)
  })

  it('tells nothing about an info finding', async () => {
    sidebar.getState().setOpen(true)
    mount({ ...QUIET, findings: [{ id: FINDING, severity: 'info' }] })
    act(() => focus.getState().setFindings([{ id: FINDING, at: 1 }]))
    await pass(60_000)
    expect(sendBenchNotice).not.toHaveBeenCalled()
  })

  it('tells nothing about a finding that had its tag before the screen was mounted', async () => {
    sidebar.getState().setOpen(true)
    focus.getState().setFindings([{ id: FINDING, at: 1 }])
    const view = mount()
    view.rerender({ ...QUIET, findings: [{ id: FINDING, severity: 'critical' }] })
    await pass(60_000)
    expect(sendBenchNotice).not.toHaveBeenCalled()
  })

  it('tells a stopped recording and an opened run by their run id', async () => {
    sidebar.getState().setOpen(true)
    const view = mount()
    view.rerender({ ...QUIET, events: { stopped: RUN, opened: null } })
    await pass(0)
    view.rerender({ ...QUIET, events: { stopped: RUN, opened: RUN } })
    await pass(0)
    // back to live and opened again: nothing more
    view.rerender({ ...QUIET, events: { stopped: RUN, opened: null } })
    view.rerender({ ...QUIET, events: { stopped: RUN, opened: RUN } })
    await pass(60_000)
    expect(sendBenchNotice.mock.calls).toEqual([
      ['stopped', RUN],
      ['opened', RUN]
    ])
  })

  it('drops an event that happens while the sidebar is closed', async () => {
    const view = mount()
    view.rerender({ ...QUIET, events: { stopped: RUN, opened: null } })
    await pass(0)
    act(() => sidebar.getState().setOpen(true))
    await pass(60_000)
    expect(sendBenchNotice).not.toHaveBeenCalled()
  })
})

describe('useBenchNotices — one flight, and silence', () => {
  it('keeps one notice in flight: the next goes when the first has settled', async () => {
    sidebar.getState().setOpen(true)
    let settle: (told: boolean) => void = () => undefined
    sendBenchNotice.mockImplementationOnce(
      () =>
        new Promise<boolean>((resolve) => {
          settle = resolve
        })
    )
    const view = mount()
    view.rerender({ ...QUIET, events: { stopped: RUN, opened: null } })
    await pass(0)
    view.rerender({ ...QUIET, events: { stopped: RUN, opened: RUN } })
    await pass(10_000)
    expect(sendBenchNotice.mock.calls).toEqual([['stopped', RUN]])
    await act(async () => {
      settle(true)
      await Promise.resolve()
    })
    await pass(0)
    expect(sendBenchNotice.mock.calls).toEqual([
      ['stopped', RUN],
      ['opened', RUN]
    ])
  })

  it('is silent about a refused notice (409, 422, 503) and goes on with the next', async () => {
    sidebar.getState().setOpen(true)
    // what `sendBenchNotice` resolves when the server declined: SOL was not told
    sendBenchNotice.mockResolvedValueOnce(false)
    const view = mount()
    addPart(ELBOW)
    await pass(BENCH_NOTICE_QUIET_MS)
    expect(sendBenchNotice.mock.calls).toEqual([['added', ELBOW]])
    // no retry, nothing taken off the bench, the sidebar as it was
    await pass(60_000)
    expect(sendBenchNotice).toHaveBeenCalledTimes(1)
    expect(layout.getState().model.items.map((item) => item.id)).toEqual([ELBOW])
    expect(sidebar.getState().open).toBe(true)
    view.rerender({ ...QUIET, events: { stopped: RUN, opened: null } })
    await pass(0)
    expect(sendBenchNotice).toHaveBeenLastCalledWith('stopped', RUN)
  })

  it('is silent when the send itself fails, and goes on with the next', async () => {
    sidebar.getState().setOpen(true)
    sendBenchNotice.mockRejectedValueOnce(new Error('offline'))
    const view = mount()
    view.rerender({ ...QUIET, events: { stopped: RUN, opened: null } })
    await pass(0)
    view.rerender({ ...QUIET, events: { stopped: RUN, opened: RUN } })
    await pass(0)
    expect(sendBenchNotice.mock.calls).toEqual([
      ['stopped', RUN],
      ['opened', RUN]
    ])
  })

  it('sends nothing with no project', async () => {
    sidebar.getState().setOpen(true)
    const view = mount(QUIET, null)
    addPart(ELBOW)
    view.rerender({ ...QUIET, events: { stopped: RUN, opened: RUN } })
    await pass(60_000)
    expect(sendBenchNotice).not.toHaveBeenCalled()
  })

  it('sends nothing after the screen is gone', async () => {
    sidebar.getState().setOpen(true)
    const view = mount()
    addPart(ELBOW)
    await pass(1000)
    view.unmount()
    await pass(60_000)
    expect(sendBenchNotice).not.toHaveBeenCalled()
    expect(vi.getTimerCount()).toBe(0)
  })
})
