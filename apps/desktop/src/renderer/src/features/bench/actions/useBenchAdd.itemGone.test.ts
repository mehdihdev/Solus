// SOLUSDEV-330 P2 fixes (DA1): an add whose item has left before its start answers. The session
// the start opened is stopped when nothing it carries is on the bench any more (the take-off that
// removed its last part could not see it); a restart is never asked for an item that is gone; a
// confirm nobody answered counts as "Not now".
import { act, renderHook, type RenderHookResult } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { stopBenchSession, type BenchSession } from '../../../lib/api/resources'
import type { BenchItem, PartView } from '../benchScreen.types'
import { startBenchItem, type BenchStart } from '../data/benchSessionStart'
import { useBenchLayoutStore } from '../layout/benchLayoutStore'
import { useBenchAdd, type BenchAdd, type BenchAddArgs } from './useBenchAdd'

vi.mock('../../../lib/api/resources', () => ({
  createBenchSession: vi.fn(),
  stopBenchSession: vi.fn()
}))
vi.mock('../data/benchSessionStart', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../data/benchSessionStart')>()),
  startBenchItem: vi.fn()
}))
const start = vi.mocked(startBenchItem)
const stopSession = vi.mocked(stopBenchSession)

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = uuid(9000)
const ARM = uuid(10)
const ELBOW = uuid(11)
const WRIST = uuid(12)
const SENSOR = uuid(20)
const store = useBenchLayoutStore

const view = (id: string, rootId: string, name: string): PartView =>
  ({ entity_id: id, root_id: rootId, name, robot_name: null, subassembly: null }) as PartView
const VIEWS: PartView[] = [
  view(ELBOW, ARM, 'elbow'),
  view(WRIST, ARM, 'wrist'),
  view(SENSOR, SENSOR, 'load cell')
]
type Subject = NonNullable<BenchSession['subject']>
const session = (
  n: number,
  subject: Partial<Subject>,
  extra: Partial<BenchSession> = {}
): BenchSession =>
  ({
    id: uuid(100 + n),
    mode: 'real',
    status: 'active',
    link: 'connected',
    mine: true,
    part_ids: [],
    subject: { kind: 'part', root_id: null, name: 'x', part_ids: [], ...subject },
    recording: null,
    ...extra
  }) as BenchSession
/** The session a start of the lone sensor opens. */
const OPENED = session(1, { kind: 'part', root_id: SENSOR })
const items = (): BenchItem[] => store.getState().model.items
const flush = (): Promise<void> => act(async () => {})

/** A start whose answer the test gives later. */
function heldStart(): { answer: (value: BenchStart) => void; fail: (error: Error) => void } {
  let answer: (value: BenchStart) => void = () => {}
  let fail: (error: Error) => void = () => {}
  start.mockReturnValueOnce(
    new Promise<BenchStart>((resolve, reject) => {
      answer = resolve
      fail = reject
    })
  )
  return { answer: (value) => answer(value), fail: (error) => fail(error) }
}

const refetchViews = vi.fn()
const onStarted = vi.fn()
const onStopped = vi.fn()
const mount = (extra: Partial<BenchAddArgs> = {}): RenderHookResult<BenchAdd, unknown> =>
  renderHook(() =>
    useBenchAdd({
      projectId: PROJECT,
      views: VIEWS,
      sessions: [],
      refetchViews,
      onStarted,
      onStopped,
      ...extra
    })
  )

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  store.getState().open({ email: null, projectId: 'reset' })
  store.getState().open({ email: 'ana@example.test', projectId: PROJECT })
  start.mockResolvedValue({ session: OPENED })
  stopSession.mockImplementation(async (_project, id) => ({ ...OPENED, id, status: 'ended' }))
})

describe('useBenchAdd: the session a start returns', () => {
  it('hands the session to the screen when its item is still on the bench', async () => {
    const { result } = mount()
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))

    expect(onStarted).toHaveBeenCalledExactlyOnceWith(OPENED)
    expect(stopSession).not.toHaveBeenCalled()
    expect(onStopped).not.toHaveBeenCalled()
  })

  it('stops the session it opened when the item was taken off while the start ran', async () => {
    const held = heldStart()
    const { result } = mount()
    act(() => void result.current.add({ id: SENSOR, kind: 'part' }))
    act(() => store.getState().removeItem(SENSOR))
    await act(async () => held.answer({ session: OPENED }))

    expect(stopSession.mock.calls).toEqual([[PROJECT, OPENED.id]])
    expect(onStopped).toHaveBeenCalledExactlyOnceWith(OPENED.id)
    expect(onStarted).not.toHaveBeenCalled()
    expect(refetchViews).toHaveBeenCalledTimes(1)
    expect(items()).toEqual([])
    expect(result.current.error).toBeNull()
  })

  it('stops nothing when nothing had to start, although the item has left', async () => {
    const held = heldStart()
    const { result } = mount()
    act(() => void result.current.add({ id: SENSOR, kind: 'part' }))
    act(() => store.getState().removeItem(SENSOR))
    await act(async () => held.answer({ session: null }))

    expect(stopSession).not.toHaveBeenCalled()
    expect(onStarted).not.toHaveBeenCalled()
  })

  it("never stops a session that is not the person's own", async () => {
    const held = heldStart()
    const { result } = mount()
    act(() => void result.current.add({ id: SENSOR, kind: 'part' }))
    act(() => store.getState().removeItem(SENSOR))
    await act(async () => held.answer({ session: { ...OPENED, mine: false } }))

    expect(stopSession).not.toHaveBeenCalled()
  })

  it('keeps a session that still carries a part on the bench (the take-off rule)', async () => {
    // The arm is on the bench with its elbow; the wrist is added and taken off again while its
    // start runs. The start attached to the arm's session, which still carries the elbow.
    store.getState().addItems([{ id: ARM, kind: 'robot', part_ids: [ELBOW] }], 'menu')
    const widened = session(2, { kind: 'parts', root_id: ARM, part_ids: [ELBOW, WRIST] })
    const held = heldStart()
    const { result } = mount()
    act(() => void result.current.add({ id: ARM, kind: 'robot', part_ids: [WRIST] }))
    act(() => store.getState().removePart(WRIST, [ELBOW, WRIST], ARM))
    await act(async () => held.answer({ session: widened }))

    expect(stopSession).not.toHaveBeenCalled()
    expect(onStarted).toHaveBeenCalledExactlyOnceWith(widened)
    expect(items()).toMatchObject([{ id: ARM, part_ids: [ELBOW] }])
  })
})

describe('useBenchAdd: a session that was left behind', () => {
  it('stops the session of picked parts that all left, the robot item staying', async () => {
    store.getState().addItems([{ id: ARM, kind: 'robot', part_ids: [ELBOW] }], 'menu')
    const opened = session(3, { kind: 'parts', root_id: ARM, part_ids: [WRIST] })
    const held = heldStart()
    const { result } = mount()
    act(() => void result.current.add({ id: ARM, kind: 'robot', part_ids: [WRIST] }))
    act(() => store.getState().removePart(WRIST, [ELBOW, WRIST], ARM))
    await act(async () => held.answer({ session: opened }))

    expect(stopSession.mock.calls).toEqual([[PROJECT, opened.id]])
  })

  it('says so when the late session could not be stopped', async () => {
    stopSession.mockRejectedValue(new Error('The session could not be stopped.'))
    const held = heldStart()
    const { result } = mount()
    act(() => void result.current.add({ id: SENSOR, kind: 'part' }))
    act(() => store.getState().removeItem(SENSOR))
    await act(async () => held.answer({ session: OPENED }))

    expect(result.current.error).toBe('The session could not be stopped.')
    expect(onStopped).not.toHaveBeenCalled()
  })
})

// SOLUSDEV-330 P5-20: a robot's hardware and camera sessions, each settled by the one rule.
describe('useBenchAdd: a robot with a camera that left while its start ran', () => {
  const WRIST_CAM = uuid(13)
  const BASE_CAM = uuid(14)
  const CAM_VIEWS = [...VIEWS, view(WRIST_CAM, ARM, 'wrist camera'), view(BASE_CAM, ARM, 'base')]
  const hardware = session(4, { kind: 'robot', root_id: ARM }, { part_ids: [ELBOW, WRIST] })

  it('stops both sessions and hands neither to the screen', async () => {
    const camera = session(5, { kind: 'parts', root_id: ARM, part_ids: [WRIST_CAM] })
    const held = heldStart()
    const { result } = mount({ views: CAM_VIEWS })
    act(() => void result.current.add({ id: ARM, kind: 'robot' }))
    act(() => store.getState().removeItem(ARM))
    await act(async () => held.answer({ session: hardware, camera }))

    expect(stopSession.mock.calls).toEqual([
      [PROJECT, hardware.id],
      [PROJECT, camera.id]
    ])
    expect(onStopped.mock.calls).toEqual([[hardware.id], [camera.id]])
    expect(onStarted).not.toHaveBeenCalled()
    expect(refetchViews).toHaveBeenCalledTimes(1)
  })

  it('stops the hardware session and hands over a re-used camera session that still carries a camera', async () => {
    store.getState().addItems([{ id: BASE_CAM, kind: 'part' }], 'menu')
    const elbow = session(7, { kind: 'parts', root_id: ARM, part_ids: [ELBOW] })
    const reused = session(6, { kind: 'parts', root_id: ARM, part_ids: [BASE_CAM, WRIST_CAM] })
    const held = heldStart()
    const { result } = mount({ views: CAM_VIEWS })
    act(() => void result.current.add({ id: ARM, kind: 'robot', part_ids: [ELBOW, WRIST_CAM] }))
    act(() => store.getState().removeItem(ARM))
    await act(async () => held.answer({ session: elbow, camera: reused }))

    expect(stopSession.mock.calls).toEqual([[PROJECT, elbow.id]])
    expect(onStopped).toHaveBeenCalledExactlyOnceWith(elbow.id)
    expect(onStarted).toHaveBeenCalledExactlyOnceWith(reused)
    expect(items()).toMatchObject([{ id: BASE_CAM, kind: 'part' }])
  })
})

describe('useBenchAdd: a restart for an item that is gone', () => {
  it('does not ask to restart a board for an item that left while the start ran', async () => {
    const held = heldStart()
    const { result } = mount()
    act(() => void result.current.add({ id: SENSOR, kind: 'part' }))
    act(() => store.getState().removeItem(SENSOR))
    await act(async () => held.answer({ restart: ['usb_serial:A'] }))

    expect(result.current.restart).toBeNull()
    expect(items()).toEqual([])
    // The start is no longer running: the same thing can be added again.
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))
    expect(start).toHaveBeenCalledTimes(2)
  })

  it('drops a held restart when its item is taken off, and confirming restarts nothing', async () => {
    start.mockResolvedValueOnce({ restart: ['usb_serial:A'] })
    const { result } = mount()
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))
    expect(result.current.restart).toEqual(['usb_serial:A'])

    act(() => store.getState().removeItem(SENSOR))
    expect(result.current.restart).toBeNull()
    await act(() => result.current.confirmRestart())
    expect(start).toHaveBeenCalledTimes(1)

    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))
    expect(start).toHaveBeenCalledTimes(2)
    expect(start.mock.calls[1][4]).toBe(false)
  })

  it('drops the restart of a picked part that left, the robot item staying', async () => {
    store.getState().addItems([{ id: ARM, kind: 'robot', part_ids: [ELBOW] }], 'menu')
    start.mockResolvedValueOnce({ restart: ['usb_serial:A'] })
    const { result } = mount()
    await act(() => result.current.add({ id: ARM, kind: 'robot', part_ids: [WRIST] }))
    expect(result.current.restart).toEqual(['usb_serial:A'])

    act(() => store.getState().removePart(WRIST, [ELBOW, WRIST], ARM))
    expect(result.current.restart).toBeNull()
    expect(items()).toMatchObject([{ id: ARM, part_ids: [ELBOW] }])
  })
})

describe('useBenchAdd: leaving the screen in the middle of an add', () => {
  it('takes the item off when the restart answer comes after the screen is gone', async () => {
    const held = heldStart()
    const { result, unmount } = mount()
    act(() => void result.current.add({ id: SENSOR, kind: 'part' }))
    unmount()
    held.answer({ restart: ['usb_serial:A'] })
    await flush()

    expect(items()).toEqual([])
  })

  it('takes the item off when the refusal comes after the screen is gone', async () => {
    const held = heldStart()
    const { result, unmount } = mount()
    act(() => void result.current.add({ id: SENSOR, kind: 'part' }))
    unmount()
    held.fail(new Error('offline'))
    await flush()

    expect(items()).toEqual([])
  })

  it('takes the item off when the confirm is left unanswered', async () => {
    start.mockResolvedValueOnce({ restart: ['usb_serial:A'] })
    const { result, unmount } = mount()
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))
    expect(result.current.restart).toEqual(['usb_serial:A'])
    unmount()

    expect(items()).toEqual([])
    expect(start).toHaveBeenCalledTimes(1)
  })

  it('keeps an item that was on the bench before the add', async () => {
    store.getState().addItems([{ id: SENSOR, kind: 'part' }], 'menu')
    const late = heldStart()
    const first = mount()
    act(() => void first.result.current.add({ id: SENSOR, kind: 'part' }))
    first.unmount()
    late.answer({ restart: ['usb_serial:A'] })
    await flush()
    expect(items()).toMatchObject([{ id: SENSOR }])

    start.mockResolvedValueOnce({ restart: ['usb_serial:A'] })
    const second = mount()
    await act(() => second.result.current.add({ id: SENSOR, kind: 'part' }))
    second.unmount()
    expect(items()).toMatchObject([{ id: SENSOR }])
  })

  it('keeps the item and its session when the start succeeds after the screen is gone', async () => {
    const held = heldStart()
    const { result, unmount } = mount()
    act(() => void result.current.add({ id: SENSOR, kind: 'part' }))
    unmount()
    held.answer({ session: OPENED })
    await flush()

    expect(items()).toMatchObject([{ id: SENSOR }])
    expect(stopSession).not.toHaveBeenCalled()
  })
})
