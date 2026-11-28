// SOLUSDEV-330 P2-23: adding to the bench (live-bench.md §7, §8, Appendix A). The item joins the
// window model first, then its connection starts; a restart is asked for, a refusal takes the
// item off again and is shown as the server's text.
import { act, renderHook, type RenderHookResult } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import { stopBenchSession, type BenchSession } from '../../../lib/api/resources'
import type { BenchItem, PartView } from '../benchScreen.types'
import { startBenchItem, type BenchStart } from '../data/benchSessionStart'
import { useBenchLayoutStore } from '../layout/benchLayoutStore'
import { benchOpenFor, useBenchAdd, type BenchAdd, type BenchAddArgs } from './useBenchAdd'

vi.mock('../data/benchSessionStart', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../data/benchSessionStart')>()),
  startBenchItem: vi.fn()
}))
vi.mock('../../../lib/api/resources', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../lib/api/resources')>()),
  stopBenchSession: vi.fn()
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
const TOO_MANY_SESSIONS_LINE =
  'This project already has as many sessions running as it can. Stop one first.'
/** A busy answer that names no program (the server's sentence is then never shown). */
const busyAnswer = (...refs: string[]): BenchStart => ({
  busy: refs.map((ref) => ({ device_ref: ref, holder: null, program: null })),
  message: 'The board is busy: something else has it open.'
})

const view = (id: string, rootId: string, name: string): PartView =>
  ({ entity_id: id, root_id: rootId, name, robot_name: null, subassembly: null }) as PartView
const VIEWS: PartView[] = [
  view(ELBOW, ARM, 'elbow'),
  view(WRIST, ARM, 'wrist'),
  view(SENSOR, SENSOR, 'load cell')
]
const SESSION = { id: uuid(100), status: 'active', mine: true } as BenchSession
const items = (): BenchItem[] => store.getState().model.items
const flush = (): Promise<void> => act(async () => {})

const refetchViews = vi.fn()
const mount = (extra: Partial<BenchAddArgs> = {}): RenderHookResult<BenchAdd, unknown> =>
  renderHook(() =>
    useBenchAdd({ projectId: PROJECT, views: VIEWS, sessions: [], refetchViews, ...extra })
  )

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  store.getState().open({ email: null, projectId: 'reset' })
  store.getState().open({ email: 'ana@example.test', projectId: PROJECT })
  start.mockResolvedValue({ session: SESSION })
})

describe('useBenchAdd', () => {
  it('puts the item in the model, then starts its connection', async () => {
    const onBenchAtStart: boolean[] = []
    start.mockImplementation(async () => {
      onBenchAtStart.push(items().some((item) => item.id === SENSOR))
      return { session: SESSION }
    })
    const { result } = mount()
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))

    expect(onBenchAtStart).toEqual([true])
    expect(items()).toMatchObject([{ id: SENSOR, kind: 'part', via: 'menu' }])
    expect(start).toHaveBeenCalledTimes(1)
    const [project, item, views, sessions, allowRestart] = start.mock.calls[0]
    expect(project).toBe(PROJECT)
    expect(item).toMatchObject({ id: SENSOR, kind: 'part', via: 'menu' })
    expect(views).toBe(VIEWS)
    expect(sessions).toEqual([])
    expect(allowRestart).toBe(false)
    expect(result.current.error).toBeNull()
  })

  it('starts what was asked for, stamped with how it reached the bench', async () => {
    const { result } = mount()
    await act(() => result.current.add({ id: ARM, kind: 'robot', part_ids: [WRIST] }, 'show'))

    expect(start.mock.calls[0][1]).toMatchObject({
      id: ARM,
      kind: 'robot',
      part_ids: [WRIST],
      via: 'show'
    })
    expect(items()).toMatchObject([{ id: ARM, via: 'show' }])
  })

  // SOLUSDEV-330 P5B-06 (decision 35): a stale list never skips a start. The start plans from
  // what is known now; everything else the add reads is the shown list.
  it('plans the start from what is known now, and the rest from the shown list', async () => {
    const shown = [SESSION]
    const known: BenchSession[] = []
    const { result } = mount({ sessions: shown, known })
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))
    expect(start.mock.calls[0][3]).toBe(known)

    const unknown = mount({ sessions: shown, known: null })
    await act(() => unknown.result.current.add({ id: ELBOW, kind: 'part' }))
    expect(start.mock.calls[1][3]).toEqual([])

    const fresh = mount({ sessions: shown })
    await act(() => fresh.result.current.add({ id: WRIST, kind: 'part' }))
    expect(start.mock.calls[2][3]).toBe(shown)
  })

  it('reads the part views again after a start, and not when nothing had to start', async () => {
    const { result } = mount()
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))
    expect(refetchViews).toHaveBeenCalledTimes(1)

    start.mockResolvedValue({ session: null })
    await act(() => result.current.add({ id: 'scene', kind: 'scene' }))
    expect(refetchViews).toHaveBeenCalledTimes(1)
    expect(items().map((item) => item.kind)).toEqual(['part', 'scene'])
  })
})

// SOLUSDEV-330 P5B-06, round 1 R1 ruling 4 (finding #7): only the start plan reads `known`; the
// labels and what is left behind read the shown list.
describe('useBenchAdd: the labels and what is left behind read the shown list', () => {
  const RIG = {
    id: uuid(101),
    status: 'active',
    mine: true,
    label: 'rig',
    part_ids: [SENSOR],
    subject: { kind: 'device', root_id: null, name: 'bench rig', part_ids: [] }
  } as unknown as BenchSession

  it('names a busy session item from the shown list, not from what is known', async () => {
    start.mockResolvedValue(busyAnswer())
    const { result } = mount({ sessions: [RIG], known: [] })
    await act(() => result.current.add({ id: RIG.id, kind: 'session' }))

    expect(result.current.error).toBe('Something else is using bench rig.')
  })

  it('judges what is left behind from the shown list, not from what is known', async () => {
    const opened = { ...SESSION, part_ids: [SENSOR] } as BenchSession
    const addHeld = async (extra: Partial<BenchAddArgs>): Promise<void> => {
      let answer: (value: { session: BenchSession }) => void = () => {}
      start.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))
      const { result } = mount(extra)
      act(() => void result.current.add({ id: SENSOR, kind: 'part' }))
      act(() => store.getState().removeItem(SENSOR))
      await act(async () => answer({ session: opened }))
    }
    // The rig's session item is on the bench and carries the sensor only in the shown list.
    store.getState().addItems([{ id: RIG.id, kind: 'session' }], 'menu')

    await addHeld({ sessions: [RIG], known: [] })
    expect(stopSession).not.toHaveBeenCalled()

    await addHeld({ sessions: [], known: [RIG] })
    expect(stopSession.mock.calls).toEqual([[PROJECT, opened.id]])
  })
})

describe('useBenchAdd: when nothing is added', () => {
  it('starts nothing on a full bench', async () => {
    const many = Array.from({ length: 64 }, (_, n) => ({
      id: uuid(500 + n),
      kind: 'part' as const
    }))
    store.getState().addItems(many, 'menu')
    const { result } = mount()
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))

    expect(store.getState().full).toBe(true)
    expect(start).not.toHaveBeenCalled()
    expect(items()).toHaveLength(64)
    expect(refetchViews).not.toHaveBeenCalled()
  })

  it('adds nothing while the bench is open on another project', async () => {
    const { result } = mount({ projectId: uuid(9001) })
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))

    expect(items()).toEqual([])
    expect(start).not.toHaveBeenCalled()
  })

  it('starts one item once while its start is still running', async () => {
    let release: (value: { session: BenchSession }) => void = () => {}
    start.mockReturnValue(new Promise((resolve) => (release = resolve)))
    const { result } = mount()
    act(() => {
      void result.current.add({ id: SENSOR, kind: 'part' })
      void result.current.add({ id: SENSOR, kind: 'part' })
    })
    expect(start).toHaveBeenCalledTimes(1)
    release({ session: SESSION })
    await flush()

    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))
    expect(start).toHaveBeenCalledTimes(2)
  })
})

describe('useBenchAdd: a board that would restart', () => {
  beforeEach(() => {
    start.mockResolvedValueOnce({ restart: ['usb_serial:A'] })
  })

  it('returns the boards to confirm and does nothing more by itself', async () => {
    const { result } = mount()
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))

    expect(result.current.restart).toEqual(['usb_serial:A'])
    expect(start).toHaveBeenCalledTimes(1)
    expect(items()).toMatchObject([{ id: SENSOR }])
    expect(refetchViews).not.toHaveBeenCalled()
  })

  it('retries with allow_restart once the person confirms', async () => {
    const { result } = mount()
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))
    await act(() => result.current.confirmRestart())

    expect(start).toHaveBeenCalledTimes(2)
    expect(start.mock.calls[1][1]).toMatchObject({ id: SENSOR, kind: 'part' })
    expect(start.mock.calls[1][4]).toBe(true)
    expect(result.current.restart).toBeNull()
    expect(items()).toMatchObject([{ id: SENSOR }])
    expect(refetchViews).toHaveBeenCalledTimes(1)
  })

  it('takes the item off again when the person says not now', async () => {
    const { result } = mount()
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))
    act(() => result.current.cancelRestart())

    expect(result.current.restart).toBeNull()
    expect(items()).toEqual([])
    expect(start).toHaveBeenCalledTimes(1)
  })

  it('asks for each board in turn when two starts would restart one', async () => {
    start.mockResolvedValueOnce({ restart: ['usb_serial:B'] })
    const { result } = mount()
    await act(async () => {
      await Promise.all([
        result.current.add({ id: SENSOR, kind: 'part' }),
        result.current.add({ id: ARM, kind: 'robot' })
      ])
    })
    expect(result.current.restart).toEqual(['usb_serial:A'])

    act(() => result.current.cancelRestart())
    expect(result.current.restart).toEqual(['usb_serial:B'])
    expect(items()).toMatchObject([{ id: ARM }])
  })
})

// W1 ruling 7: the server's line has a count and no next step; the bench says its own words.
describe('useBenchAdd: a start refused for too many sessions', () => {
  it('says its own sentence, with no number, and takes the item off', async () => {
    const raw = '4 sessions already active in this project'
    start.mockRejectedValue(new ApiError(409, 'too_many_sessions', raw))
    const { result } = mount()
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))

    expect(items()).toEqual([])
    expect(result.current.error).toBe(TOO_MANY_SESSIONS_LINE)
  })

  it('a camera start refused beside a hardware start says it too (review r2, finding 6)', async () => {
    const raw = '4 sessions already active in this project'
    start.mockResolvedValue({
      session: SESSION,
      cameraRefused: raw,
      cameraRefusedCode: 'too_many_sessions'
    })
    const { result } = mount()
    await act(() => result.current.add({ id: ARM, kind: 'robot' }))

    expect(items()).toMatchObject([{ id: ARM, kind: 'robot' }])
    expect(result.current.error).toBe(TOO_MANY_SESSIONS_LINE)
  })
})

describe('useBenchAdd: a refused start', () => {
  it('takes the item off and returns the server message as text', async () => {
    start.mockRejectedValue(new ApiError(409, 'not_found', 'The part is not in this project.'))
    const { result } = mount()
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))

    expect(items()).toEqual([])
    expect(result.current.error).toBe('The part is not in this project.')
    expect(refetchViews).not.toHaveBeenCalled()

    act(() => result.current.dismissError())
    expect(result.current.error).toBeNull()
  })

  it('names the board something else is using, by its headline else its ref', async () => {
    start.mockResolvedValue(busyAnswer('usb_serial:A', 'usb_serial:B'))
    const headlines = new Map([['usb_serial:A', 'USB adapter']])
    const { result } = mount({ headlines })
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))

    expect(items()).toEqual([])
    expect(result.current.error).toBe('Something else is using USB adapter and usb_serial:B.')
  })

  it('names what was added when a busy answer lists no board', async () => {
    start.mockResolvedValue(busyAnswer())
    const { result } = mount()
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))

    expect(result.current.error).toBe('Something else is using load cell.')
  })

  it('keeps what was on the bench when a widening add is refused', async () => {
    store.getState().addItems([{ id: ARM, kind: 'robot', part_ids: [ELBOW] }], 'menu')
    start.mockRejectedValue(new ApiError(503, 'source_unavailable', 'The board did not answer.'))
    const { result } = mount()
    await act(() => result.current.add({ id: ARM, kind: 'robot', part_ids: [WRIST] }))
    expect(items()).toMatchObject([{ id: ARM, kind: 'robot', part_ids: [ELBOW] }])

    await act(() => result.current.add({ id: ARM, kind: 'robot' }))
    expect(items()).toMatchObject([{ id: ARM, kind: 'robot', part_ids: [ELBOW] }])
    expect(result.current.error).toBe('The board did not answer.')
  })

  it('leaves an item that was already on the bench', async () => {
    store.getState().addItems([{ id: SENSOR, kind: 'part' }], 'menu')
    start.mockRejectedValue(new Error('offline'))
    const { result } = mount()
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }))

    expect(items()).toMatchObject([{ id: SENSOR }])
    expect(result.current.error).toBe('offline')
  })

  it('touches nothing once the bench has moved to another project', async () => {
    let fail: (error: Error) => void = () => {}
    start.mockReturnValue(new Promise((_resolve, reject) => (fail = reject)))
    const { result } = mount()
    act(() => void result.current.add({ id: SENSOR, kind: 'part' }))
    act(() => {
      store.getState().open({ email: 'ana@example.test', projectId: uuid(9001) })
      store.getState().addItems([{ id: SENSOR, kind: 'part' }], 'menu')
    })
    await act(async () => fail(new Error('late')))

    expect(items()).toMatchObject([{ id: SENSOR }])
    expect(result.current.error).toBeNull()
  })
})

// SOLUSDEV-330 P5-20: a robot's two sessions reach the screen; a camera refusal keeps the robot.
describe('useBenchAdd: a robot with a camera', () => {
  const CAMERA = { id: uuid(101), status: 'active', mine: true } as BenchSession
  const NO_KEY = 'This camera has no device key.'

  it('hands the hardware session and then the camera session to the screen, reading once', async () => {
    start.mockResolvedValue({ session: SESSION, camera: CAMERA })
    const onStarted = vi.fn()
    const { result } = mount({ onStarted })
    await act(() => result.current.add({ id: ARM, kind: 'robot' }))

    expect(onStarted.mock.calls).toEqual([[SESSION], [CAMERA]])
    expect(refetchViews).toHaveBeenCalledTimes(1)
    expect(result.current.error).toBeNull()
  })

  it('keeps the robot and its hardware session when the camera start is refused', async () => {
    start.mockResolvedValue({ session: SESSION, cameraRefused: NO_KEY })
    const onStarted = vi.fn()
    const { result } = mount({ onStarted })
    await act(() => result.current.add({ id: ARM, kind: 'robot' }))

    expect(items()).toMatchObject([{ id: ARM, kind: 'robot' }])
    expect(onStarted).toHaveBeenCalledExactlyOnceWith(SESSION)
    expect(result.current.error).toBe(NO_KEY)
    expect(stopSession).not.toHaveBeenCalled()
  })

  it('takes a lone camera part off and shows the refusal, as any refused start', async () => {
    start.mockRejectedValue(new ApiError(422, 'no_device_key', NO_KEY))
    const onStarted = vi.fn()
    const { result } = mount({ onStarted })
    await act(() => result.current.add({ id: uuid(50), kind: 'part' }))

    expect(items()).toEqual([])
    expect(result.current.error).toBe(NO_KEY)
    expect(onStarted).not.toHaveBeenCalled()
    expect(refetchViews).not.toHaveBeenCalled()
  })
})

// SOLUSDEV-330 P8-17 (8.4): a robot a "Show on Live Bench" added stays on the bench, Not
// connected, when its start is refused for hardware availability; `connect` posts its start again.
const NOT_FOUND = new ApiError(404, 'device_not_found', 'The board is not connected.')
const NO_RUNNER = new ApiError(503, 'source_unavailable', 'Nothing runs the boards here.')
const TOO_MANY = new ApiError(409, 'too_many_sessions', 'Too many sessions.')
const NOT_A_ROBOT = new ApiError(422, 'validation_error', 'That is not a robot.')
const onBench = (): BenchItem | undefined => items().find((item) => item.id === ARM)

describe('useBenchAdd: a robot kept on the bench as Not connected', () => {
  it.each([
    ['404 device_not_found', NOT_FOUND],
    ['503 source_unavailable', NO_RUNNER]
  ])('keeps a shown robot refused with %s and says nothing more', async (_name, error) => {
    start.mockRejectedValue(error)
    const { result } = mount()
    await act(() => result.current.add({ id: ARM, kind: 'robot' }, 'show'))

    expect(items()).toMatchObject([{ id: ARM, kind: 'robot', via: 'show' }])
    expect(result.current.error).toBeNull()
    expect(refetchViews).not.toHaveBeenCalled()
  })

  it('keeps a shown robot after the busy answer, which is said as before', async () => {
    start.mockResolvedValue(busyAnswer('usb_serial:A'))
    const { result } = mount()
    await act(() => result.current.add({ id: ARM, kind: 'robot' }, 'show'))

    expect(items()).toMatchObject([{ id: ARM, via: 'show' }])
    expect(result.current.error).toBe('Something else is using usb_serial:A.')
  })

  it('keeps a shown robot whose restart confirm is declined', async () => {
    start.mockResolvedValueOnce({ restart: ['usb_serial:A'] })
    const { result } = mount()
    await act(() => result.current.add({ id: ARM, kind: 'robot' }, 'show'))
    act(() => result.current.cancelRestart())

    expect(result.current.restart).toBeNull()
    expect(items()).toMatchObject([{ id: ARM, via: 'show' }])
    expect(result.current.error).toBeNull()
  })

  it('keeps a shown robot whose confirm is left unanswered when the screen goes', async () => {
    start.mockResolvedValueOnce({ restart: ['usb_serial:A'] })
    const { result, unmount } = mount()
    await act(() => result.current.add({ id: ARM, kind: 'robot' }, 'show'))
    unmount()

    expect(items()).toMatchObject([{ id: ARM, via: 'show' }])
  })

  it.each([
    ['404 device_not_found', NOT_FOUND],
    ['503 source_unavailable', NO_RUNNER],
    ['409 device_busy', null]
  ])('takes a menu add refused with %s back, as before', async (_name, error) => {
    if (error === null) start.mockResolvedValue(busyAnswer())
    else start.mockRejectedValue(error)
    const { result } = mount()
    await act(() => result.current.add({ id: ARM, kind: 'robot' }))

    expect(items()).toEqual([])
    expect(result.current.error).not.toBeNull()
  })

  it.each([
    ['409 too_many_sessions', TOO_MANY, TOO_MANY_SESSIONS_LINE],
    ['a 422', NOT_A_ROBOT, NOT_A_ROBOT.message]
  ])('takes a shown robot refused with %s back, as before', async (_name, error, line) => {
    start.mockRejectedValue(error)
    const { result } = mount()
    await act(() => result.current.add({ id: ARM, kind: 'robot' }, 'show'))

    expect(items()).toEqual([])
    expect(result.current.error).toBe(line)
  })

  it('takes a shown part refused for availability back: only a robot is kept', async () => {
    start.mockRejectedValue(NOT_FOUND)
    const { result } = mount()
    await act(() => result.current.add({ id: SENSOR, kind: 'part' }, 'show'))

    expect(items()).toEqual([])
  })
})

describe("useBenchAdd: a kept robot's connect", () => {
  it('connect posts the same start once, and the session reaches the screen', async () => {
    start.mockRejectedValueOnce(NOT_FOUND)
    const onStarted = vi.fn()
    const { result } = mount({ onStarted })
    await act(() => result.current.add({ id: ARM, kind: 'robot' }, 'show'))
    const kept = onBench() as BenchItem
    await act(() => result.current.connect(kept))

    expect(start).toHaveBeenCalledTimes(2)
    expect(start.mock.calls[1][1]).toEqual(kept)
    expect(start.mock.calls[1][4]).toBe(false)
    expect(onStarted).toHaveBeenCalledExactlyOnceWith(SESSION)
    expect(onBench()).toEqual(kept)
    expect(refetchViews).toHaveBeenCalledTimes(1)
  })

  it('keeps the robot and its button through a second refusal, with no retry', async () => {
    start.mockRejectedValue(NOT_FOUND)
    const { result } = mount()
    await act(() => result.current.add({ id: ARM, kind: 'robot' }, 'show'))
    await act(() => result.current.connect(onBench() as BenchItem))

    expect(start).toHaveBeenCalledTimes(2)
    expect(items()).toMatchObject([{ id: ARM, via: 'show' }])
    expect(result.current.error).toBeNull()
  })

  it('connect may ask the restart confirm, and keeps the robot when it is declined', async () => {
    const RESTART = { restart: ['usb_serial:A'] }
    start.mockRejectedValueOnce(NOT_FOUND).mockResolvedValueOnce(RESTART)
    start.mockResolvedValueOnce(RESTART)
    const { result } = mount()
    await act(() => result.current.add({ id: ARM, kind: 'robot' }, 'show'))
    await act(() => result.current.connect(onBench() as BenchItem))
    expect(result.current.restart).toEqual(['usb_serial:A'])

    act(() => result.current.cancelRestart())
    expect(items()).toMatchObject([{ id: ARM, via: 'show' }])

    await act(() => result.current.connect(onBench() as BenchItem))
    await act(() => result.current.confirmRestart())
    expect(start).toHaveBeenCalledTimes(4)
    expect(start.mock.calls[3][4]).toBe(true)
  })

  it('connect keeps the robot when another refusal answers, and says it', async () => {
    start
      .mockRejectedValueOnce(NOT_FOUND)
      .mockRejectedValueOnce(new ApiError(409, 'too_many_sessions', 'Too many sessions.'))
    const { result } = mount()
    await act(() => result.current.add({ id: ARM, kind: 'robot' }, 'show'))
    await act(() => result.current.connect(onBench() as BenchItem))

    expect(items()).toMatchObject([{ id: ARM, via: 'show' }])
    expect(result.current.error).toBe(TOO_MANY_SESSIONS_LINE)
  })

  it('connect posts nothing for an item that is not on the bench, or while its start runs', async () => {
    const { result } = mount()
    const gone: BenchItem = { id: ARM, kind: 'robot', via: 'show', added_at: 1 }
    await act(() => result.current.connect(gone))
    expect(start).not.toHaveBeenCalled()

    let answer: (value: { session: BenchSession }) => void = () => {}
    start.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))
    act(() => void result.current.add({ id: ARM, kind: 'robot' }, 'show'))
    await act(() => result.current.connect(onBench() as BenchItem))
    expect(start).toHaveBeenCalledTimes(1)
    await act(async () => answer({ session: SESSION }))
  })
})

describe('benchOpenFor', () => {
  it('is true only for the project the layout store is open on', () => {
    expect(benchOpenFor(store.getState().scope, PROJECT)).toBe(true)
    expect(benchOpenFor(store.getState().scope, uuid(9001))).toBe(false)
    expect(benchOpenFor(null, PROJECT)).toBe(false)
    expect(benchOpenFor('not json', PROJECT)).toBe(false)
    expect(benchOpenFor(store.getState().scope, null)).toBe(false)
  })
})
