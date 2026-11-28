// SOLUSDEV-330 P2 fixes (DA1): what the bench does NOT tell SOL (live-bench.md Appendix D). The
// findings a restored bench is found with are its starting state; a notice that waited behind a
// live turn is dropped once the sidebar is closed or the bench is left; a session SOL started
// that widens an item is SOL's own add.
import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchNoticeEvent } from '@solus/shared-types'
import type { BenchSession } from '../../../lib/api/resources'
import { useSolSidebarStore } from '../../sol/sidebar/solSidebarStore'
import { useSolChat, type SolChat } from '../../sol/useSolChat'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { useBenchLayoutStore } from '../layout/benchLayoutStore'
import { useAdoptSolSessions } from '../layout/useAdoptSolSessions'
import { BENCH_NOTICE_QUIET_MS } from './benchNoticePlanner'
import { useBenchNotices, type BenchNoticeInputs } from './useBenchNotices'

vi.mock('../../sol/useSolChat', () => ({ useSolChat: vi.fn() }))

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = uuid(9000)
const EMAIL = 'ana@example.test'
const ROBOT = uuid(1)
const ELBOW = uuid(2)
const WRIST = uuid(3)
const FINDING = uuid(70)
const LATER = uuid(71)

const layout = useBenchLayoutStore
const sidebar = useSolSidebarStore
const focus = useBenchFindingFocusStore
type Wanted = () => boolean
const sendBenchNotice =
  vi.fn<(event: BenchNoticeEvent, ref: string, stillWanted?: Wanted) => Promise<boolean>>()
/** The event and the id of every notice sent, without the check handed over with it. */
const told = (): [string, string][] =>
  sendBenchNotice.mock.calls.map(([event, ref]) => [event, ref])

type Given = Pick<BenchNoticeInputs, 'findings' | 'events' | 'findingsSettled' | 'parts'> & {
  sessions?: BenchSession[]
}
const QUIET: Given = { findings: [], events: { stopped: null, opened: null } }

/** The hook as the screen mounts it, beside the hook that adopts the sessions SOL started. */
function mount(given: Given = QUIET): { rerender: (next: Given) => void; unmount: () => void } {
  return renderHook(
    ({ sessions = [], ...props }: Given) => {
      const model = useBenchLayoutStore((s) => s.model)
      const sidebarOpen = useSolSidebarStore((s) => s.open)
      useAdoptSolSessions(sessions)
      useBenchNotices(PROJECT, { model, sidebarOpen, sessions, ...props })
    },
    { initialProps: given }
  )
}

const pass = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
const solSession = (subject: NonNullable<BenchSession['subject']>): BenchSession => ({
  id: uuid(101),
  mode: 'real',
  provider: 'robot',
  status: 'active',
  link: 'connected',
  label: 'Arm',
  created_at: '2026-11-18T10:00:00Z',
  ended_at: null,
  device: null,
  device_ids: [],
  counts: { ingested: 0, unresolved: 0 },
  last_summary: null,
  mine: true,
  started_via: 'sol',
  part_ids: [],
  subject
})

beforeEach(() => {
  vi.useFakeTimers()
  localStorage.clear()
  layout.getState().open({ email: null, projectId: 'reset' })
  layout.getState().open({ email: EMAIL, projectId: PROJECT })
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

describe('useBenchNotices: the findings a restored bench is found with', () => {
  it('tells nothing about open findings that load after the screen is mounted', async () => {
    sidebar.getState().setOpen(true)
    const view = mount({ ...QUIET, findingsSettled: false })
    // The part views and the findings answer; the tags are set one render later.
    view.rerender({
      ...QUIET,
      findings: [{ id: FINDING, severity: 'critical' }],
      findingsSettled: true
    })
    act(() => focus.getState().setFindings([{ id: FINDING, at: 1 }]))
    await pass(60_000)
    expect(sendBenchNotice).not.toHaveBeenCalled()

    // A finding raised after that first read is news.
    view.rerender({
      ...QUIET,
      findings: [
        { id: FINDING, severity: 'critical' },
        { id: LATER, severity: 'warning' }
      ],
      findingsSettled: true
    })
    act(() =>
      focus.getState().setFindings([
        { id: FINDING, at: 1 },
        { id: LATER, at: 2 }
      ])
    )
    await pass(0)
    expect(told()).toEqual([['finding', LATER]])
  })

  it('tells nothing while the first read has not completed', async () => {
    sidebar.getState().setOpen(true)
    const view = mount({ ...QUIET, findingsSettled: false })
    view.rerender({
      ...QUIET,
      findings: [{ id: FINDING, severity: 'warning' }],
      findingsSettled: false
    })
    act(() => focus.getState().setFindings([{ id: FINDING, at: 1 }]))
    await pass(60_000)
    expect(sendBenchNotice).not.toHaveBeenCalled()
  })
})

describe('useBenchNotices: a part that joins with findings already open on it', () => {
  const onPart = (id: string, partId: string): NonNullable<Given['findings']>[number] => ({
    id,
    severity: 'critical',
    subjects: [partId],
    robot_id: null
  })
  const parts = (...ids: string[]): NonNullable<Given['parts']> =>
    ids.map((partId) => ({ partId, view: { root_id: partId } }))

  it('sends the added notice, none for what was open, then a later finding after it', async () => {
    sidebar.getState().setOpen(true)
    const settled = { ...QUIET, findingsSettled: true }
    const view = mount({ ...settled, parts: parts(ELBOW) })
    await pass(0)

    act(() => {
      layout.getState().addItems([{ id: WRIST, kind: 'part' }], 'menu')
    })
    view.rerender({ ...settled, parts: parts(ELBOW, WRIST), findings: [onPart(FINDING, WRIST)] })
    act(() => focus.getState().setFindings([{ id: FINDING, at: 1 }]))
    await pass(1000)
    view.rerender({
      ...settled,
      parts: parts(ELBOW, WRIST),
      findings: [onPart(FINDING, WRIST), onPart(LATER, WRIST)]
    })
    act(() =>
      focus.getState().setFindings([
        { id: FINDING, at: 1 },
        { id: LATER, at: 2 }
      ])
    )
    await pass(0)
    expect(sendBenchNotice).not.toHaveBeenCalled()

    await pass(BENCH_NOTICE_QUIET_MS)
    expect(told()).toEqual([
      ['added', WRIST],
      ['finding', LATER]
    ])
  })

  it('takes a finding about the robot of a part that joins as open on that part', async () => {
    sidebar.getState().setOpen(true)
    const settled = { ...QUIET, findingsSettled: true }
    const view = mount({ ...settled, parts: [] })
    await pass(0)
    act(() => {
      layout.getState().addItems([{ id: WRIST, kind: 'part' }], 'menu')
    })
    const robotLevel = { id: FINDING, severity: 'warning' as const, subjects: [], robot_id: WRIST }
    view.rerender({ ...settled, parts: parts(WRIST), findings: [robotLevel] })
    act(() => focus.getState().setFindings([{ id: FINDING, at: 1 }]))
    await pass(60_000)
    expect(told()).toEqual([['added', WRIST]])
  })
})

describe('useBenchNotices: a robot that becomes whole on the bench (entry 405)', () => {
  it('tells nothing about its robot-level findings that enter the set with it', async () => {
    sidebar.getState().setOpen(true)
    act(() => {
      layout.getState().addItems([{ id: ROBOT, kind: 'robot', part_ids: [ELBOW] }], 'menu')
    })
    const settled = {
      ...QUIET,
      findingsSettled: true,
      parts: [{ partId: ELBOW, view: { root_id: ROBOT } }]
    }
    const view = mount(settled)
    await pass(60_000)
    sendBenchNotice.mockClear()
    // Its only part is on the bench already: the person adds the whole robot, and its
    // robot-level finding enters the bench's set in the same render (as `useBenchFindings` does).
    const robotLevel = { id: FINDING, severity: 'warning' as const, subjects: [], robot_id: ROBOT }
    act(() => {
      layout.getState().addItems([{ id: ROBOT, kind: 'robot' }], 'menu')
      view.rerender({ ...settled, findings: [robotLevel] })
    })
    act(() => focus.getState().setFindings([{ id: FINDING, at: 1 }]))
    await pass(60_000)
    expect(told()).toEqual([['added', ROBOT]])
  })
})

describe('useBenchNotices: a notice that waits behind a live turn', () => {
  it('hands the sender a check that fails once the sidebar closes or the bench is left', async () => {
    sidebar.getState().setOpen(true)
    const view = mount()
    act(() => {
      layout.getState().addItems([{ id: ELBOW, kind: 'part' }], 'menu')
    })
    await pass(BENCH_NOTICE_QUIET_MS)
    expect(told()).toEqual([['added', ELBOW]])
    const stillWanted = sendBenchNotice.mock.calls[0][2]
    if (!stillWanted) throw new Error('no check was handed to the sender')

    expect(stillWanted()).toBe(true)
    act(() => sidebar.getState().setOpen(false))
    expect(stillWanted()).toBe(false)
    act(() => sidebar.getState().setOpen(true))
    expect(stillWanted()).toBe(true)
    view.unmount()
    expect(stillWanted()).toBe(false)
  })

  it('hands a finding notice a check that fails once the finding leaves the bench’s set', async () => {
    sidebar.getState().setOpen(true)
    const settled = { ...QUIET, findingsSettled: true }
    const view = mount(settled)
    await pass(0)
    view.rerender({ ...settled, findings: [{ id: FINDING, severity: 'warning' }] })
    act(() => focus.getState().setFindings([{ id: FINDING, at: 1 }]))
    await pass(0)
    expect(told()).toEqual([['finding', FINDING]])
    const stillWanted = sendBenchNotice.mock.calls[0][2]
    if (!stillWanted) throw new Error('no check was handed to the sender')
    expect(stillWanted()).toBe(true)

    // Its part was taken off while the notice waited behind a live turn.
    view.rerender({ ...settled, findings: [] })
    expect(stillWanted()).toBe(false)
  })
})

describe('useBenchNotices: what the server would refuse is not sent (entry 308)', () => {
  const live = (id: string): BenchSession => ({
    ...solSession({ kind: 'part', root_id: ELBOW, name: 'elbow', part_ids: [] }),
    id,
    started_via: 'bench'
  })
  const raisedBy = (id: string, session: string): NonNullable<Given['findings']>[number] => ({
    id,
    severity: 'warning',
    evidence: { session_id: session }
  })
  const S1 = uuid(201)
  const S2 = uuid(202)

  async function burst(
    findings: NonNullable<Given['findings']>,
    sessions: BenchSession[]
  ): Promise<void> {
    sidebar.getState().setOpen(true)
    const settled = { ...QUIET, findingsSettled: true, sessions }
    const view = mount(settled)
    await pass(0)
    view.rerender({ ...settled, findings })
    act(() => focus.getState().setFindings(findings.map(({ id }, at) => ({ id, at }))))
    await pass(1000)
  }

  it('sends one finding notice for a burst the project key carries', async () => {
    await burst([raisedBy(FINDING, S1), raisedBy(LATER, S2)], [])
    expect(told()).toEqual([['finding', FINDING]])
  })

  it('sends one for each live session that raised a finding of the burst', async () => {
    await burst([raisedBy(FINDING, S1), raisedBy(LATER, S2)], [live(S1), live(S2)])
    expect(told()).toEqual([
      ['finding', FINDING],
      ['finding', LATER]
    ])
  })
})

describe('useBenchNotices: an item a SOL-started session widens', () => {
  const picked = (partIds: string[]): NonNullable<BenchSession['subject']> => ({
    kind: partIds.length > 0 ? 'parts' : 'robot',
    root_id: ROBOT,
    name: 'Arm',
    part_ids: partIds
  })

  it('sends no added notice when SOL makes a menu-added robot whole', async () => {
    sidebar.getState().setOpen(true)
    const view = mount()
    act(() => {
      layout.getState().addItems([{ id: ROBOT, kind: 'robot', part_ids: [ELBOW] }], 'menu')
    })
    await pass(BENCH_NOTICE_QUIET_MS)
    expect(told()).toEqual([['added', ELBOW]])

    view.rerender({ ...QUIET, sessions: [solSession(picked([]))] })
    expect(layout.getState().model.items[0].part_ids).toBeUndefined()
    await pass(60_000)
    expect(told()).toEqual([['added', ELBOW]])
  })

  it('sends no added notice for the part a SOL-started session adds to a robot', async () => {
    sidebar.getState().setOpen(true)
    const view = mount()
    act(() => {
      layout.getState().addItems([{ id: ROBOT, kind: 'robot', part_ids: [ELBOW] }], 'menu')
    })
    await pass(BENCH_NOTICE_QUIET_MS)

    view.rerender({ ...QUIET, sessions: [solSession(picked([WRIST]))] })
    expect(layout.getState().model.items[0].part_ids).toEqual([ELBOW, WRIST])
    await pass(60_000)
    expect(told()).toEqual([['added', ELBOW]])
  })

  it('tells the part the person adds to a robot SOL put on the bench', async () => {
    sidebar.getState().setOpen(true)
    mount({ ...QUIET, sessions: [solSession(picked([ELBOW]))] })
    await pass(60_000)
    expect(sendBenchNotice).not.toHaveBeenCalled()

    act(() => {
      layout.getState().addItems([{ id: ROBOT, kind: 'robot', part_ids: [WRIST] }], 'menu')
    })
    await pass(BENCH_NOTICE_QUIET_MS)
    expect(told()).toEqual([['added', WRIST]])
  })
})
