// SOLUSDEV-330 P5b round 3, R6 ruling 1 (findings #4, #5): a return to the Live Bench starts from
// the list kept from the last visit, but that list is shown, not known now. Until the first good
// read of the return: an Add posts its start, the camera host is told the list was not read, and
// the recording follower does not take the kept list as the state as found (so a recording the
// person stopped just before leaving is not said to have ended by itself, Record is not guarded,
// and the finding tags are not reset). The client is mocked at `api.request`.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../lib/api/client'
import type { BenchSession } from '../../lib/api/resources'
import { useAuthStore } from '../../store/authStore'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { useSolSidebarStore } from '../sol/sidebar/solSidebarStore'
import type { SolChat } from '../sol/useSolChat'
import { useShellStore } from '../workspace/shellStore'
import { BenchScreen } from './BenchScreen'
import { BENCH_COPY } from './benchCopy.constants'
import type { PartView } from './benchScreen.types'
import { benchSampleRing } from './data/benchSampleRing'
import { useBenchFindingFocusStore } from './findings/benchFindingFocusStore'
import { useBenchLayoutStore } from './layout/benchLayoutStore'
import { useCameraHostStore } from './media/cameraHostStore'
import { useCameraStreamStore } from './media/cameraStreamStore'

vi.mock('../../lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/client')>()),
  api: { request: vi.fn(), requestPage: vi.fn() }
}))
const bskrChat = vi.hoisted(() => ({
  streaming: false,
  sendBenchNotice: vi.fn(async (): Promise<boolean> => true)
}))
vi.mock('../sol/useSolChat', () => ({ useSolChat: (): SolChat => bskrChat as unknown as SolChat }))
vi.mock('./benchStream', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./benchStream')>()),
  connectBenchStream: (options: { receive: (devices: never[]) => void }) => {
    queueMicrotask(() => options.receive([]))
    return () => undefined
  }
}))

const bskrRequest = vi.mocked(api.request)
const bskrPage = vi.mocked(api.requestPage)

const bskrId = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const BSKR_PROJECT = 'p1'
const BSKR_IMU = bskrId(11)
const BSKR_ELBOW = bskrId(12)
const BSKR_SESSION = bskrId(100)
const BSKR_RUN = bskrId(200)
const BSKR_SESSIONS_PATH = `/projects/${BSKR_PROJECT}/bench/sessions`
const BSKR_RUNS_PATH = `/projects/${BSKR_PROJECT}/bench/runs`
const BSKR_STOP_PATH = `${BSKR_RUNS_PATH}/${BSKR_RUN}/stop`
/** Off the page this long before the return. */
const BSKR_AWAY_MS = 25_000
/** Past the one read of the runs that would settle how a run ended. */
const BSKR_SETTLED_MS = 4_000

const bskrView = (id: string, name: string): PartView =>
  ({
    entity_id: id,
    name,
    model: null,
    root_id: id,
    robot_id: null,
    robot_name: null,
    robot_in_graph: null,
    in_graph: false,
    plain: false,
    device_keys: [`usb/${name}`],
    channels: [
      {
        name: `${name}.value`,
        unit: null,
        display: 'plot',
        range: null,
        role: null,
        declared: true,
        live: false
      }
    ],
    limits: [],
    bands: [],
    status: { kind: 'connected', at: null, session_id: null },
    subassembly: null,
    cad_node_id: null,
    truncated: false
  }) as unknown as PartView
const BSKR_VIEWS = [bskrView(BSKR_IMU, 'imu'), bskrView(BSKR_ELBOW, 'elbow')]

const BSKR_STARTED = new Date().toISOString()
const BSKR_RECORDING = { run_id: BSKR_RUN, started_at: BSKR_STARTED }
function bskrSession(extra: Partial<BenchSession> = {}): BenchSession {
  return {
    id: BSKR_SESSION,
    mode: 'real',
    provider: 'parts',
    status: 'active',
    link: 'streaming',
    label: 'imu',
    created_at: '2026-11-18T10:00:00Z',
    ended_at: null,
    device: null,
    device_ids: ['usb/imu'],
    counts: { ingested: 1, unresolved: 0 },
    last_summary: null,
    subject: { kind: 'part', root_id: BSKR_IMU, name: 'imu', part_ids: [] },
    part_ids: [BSKR_IMU],
    links: [
      {
        source: 'usb',
        device_ref: 'serial:ttyUSB0',
        label: null,
        carrier: 'serial',
        status: 'connected',
        rate_hz: 100,
        packets: 10,
        dropped: 0,
        lost_pct: 0,
        last_at: '2026-11-18T10:00:00Z',
        resolved: true
      }
    ] as unknown as BenchSession['links'],
    mine: true,
    started_via: 'bench',
    recording: null,
    ...extra
  }
}
const bskrRun = (status: string): Record<string, unknown> => ({
  id: BSKR_RUN,
  robot_id: null,
  session_id: BSKR_SESSION,
  name: 'imu',
  origin: 'live',
  status,
  started_at: BSKR_STARTED,
  ended_at: status === 'running' ? null : BSKR_STARTED,
  packet_count: 1,
  drop_count: 0,
  artifact_id: null
})

interface BskrWire {
  /** What a read of the session list answers (a promise that never settles hangs it). */
  list: () => unknown
  /** The runs a read of the runs lists. */
  runs: unknown[]
}
let bskrWire: BskrWire

type BskrOptions = { method?: string; body?: unknown } | undefined

/** The runs routes: the header's stop and start, and the runs read. */
function bskrRunsAnswer(path: string, post: boolean): unknown {
  if (path === BSKR_STOP_PATH) return bskrRun('completed')
  if (path === BSKR_RUNS_PATH && post) return { ...bskrRun('running'), id: bskrId(201) }
  return path.includes('/bench/runs?') ? { runs: bskrWire.runs, next_cursor: null } : []
}

/** The sessions routes: an add's start, the list read, a session's check. */
function bskrSessionsAnswer(path: string, post: boolean): unknown {
  if (path === BSKR_SESSIONS_PATH && post)
    return bskrSession({ id: bskrId(101), part_ids: [BSKR_ELBOW], device_ids: ['usb/elbow'] })
  if (path === BSKR_SESSIONS_PATH) return bskrWire.list()
  return { session_id: path.split('/').at(-2), parts: [], assessed_at: null, truncated: false }
}

function bskrAnswer(path: string, options: BskrOptions): unknown {
  const post = options?.method === 'POST'
  if (path.includes('/bench/part-views')) return { parts: BSKR_VIEWS, complete: true }
  if (path.startsWith(BSKR_RUNS_PATH)) return bskrRunsAnswer(path, post)
  if (path.startsWith(BSKR_SESSIONS_PATH)) return bskrSessionsAnswer(path, post)
  if (path.includes('/bench/telemetry-devices')) return { device_ids: [] }
  if (path.includes('/bench/device-recent')) return { devices: [] }
  return []
}

const bskrPass = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
const bskrSlotText = (): string =>
  document.querySelector('.bench-header__message-text')?.textContent ?? ''
const bskrRec = (): HTMLElement | null => screen.queryByRole('button', { name: /^REC / })
const bskrRecordIdle = (): HTMLElement | null =>
  screen.queryByRole('button', { name: BENCH_COPY.record.idle })
function bskrPosts(path: string): unknown[] {
  return bskrRequest.mock.calls
    .filter(([called, options]) => called === path && (options as BskrOptions)?.method === 'POST')
    .map(([, options]) => (options as BskrOptions)?.body)
}
const bskrHangs = (): unknown => new Promise(() => undefined)

/** A visit whose list read answered `sessions`, then a leave and BSKR_AWAY_MS away. `before`
 *  runs on the bench before the leave. */
async function bskrVisitedAndLeft(
  sessions: BenchSession[],
  before: () => Promise<void> = async () => undefined
): Promise<void> {
  bskrWire.list = () => sessions
  useWorkspaceStore.setState({ linked: true, project: { id: BSKR_PROJECT, name: 'Rover MK2' } })
  useBenchLayoutStore.getState().addItems([{ id: BSKR_IMU, kind: 'part' }], 'menu')
  const visit = render(<BenchScreen />)
  await bskrPass(0)
  await screen.findByRole('button', { name: 'imu' })
  await before()
  visit.unmount()
  await bskrPass(BSKR_AWAY_MS)
}

/** The person presses Stop on the header's REC; the run ended. */
async function bskrStopsInHeader(): Promise<void> {
  const rec = await waitFor(() => {
    const button = bskrRec()
    if (button === null) throw new Error('no REC')
    return button
  })
  fireEvent.click(rec)
  await waitFor(() => expect(bskrRecordIdle()).not.toBeNull())
  bskrWire.runs = [bskrRun('completed')]
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.useFakeTimers({ shouldAdvanceTime: true })
  localStorage.clear()
  useWorkspaceStore.getState().reset()
  useShellStore.getState().reset()
  useSolSidebarStore.getState().reset()
  useBenchFindingFocusStore.getState().resetScope()
  useCameraStreamStore.setState({ entries: {} })
  useCameraHostStore.getState().reset()
  benchSampleRing.reset()
  useAuthStore.setState({ accessToken: 'bench-token' })
  useBenchLayoutStore.getState().open({ email: null, projectId: 'reset' })
  useBenchLayoutStore.getState().open({ email: null, projectId: BSKR_PROJECT })
  bskrWire = { list: () => [], runs: [bskrRun('running')] }
  bskrRequest.mockImplementation(
    async (path: string, options?: unknown) => bskrAnswer(path, options as BskrOptions) as never
  )
  bskrPage.mockImplementation(
    async () => ({ data: [], meta: { has_next: false, next_cursor: null } }) as never
  )
})

afterEach(() => {
  useAuthStore.setState({ accessToken: null })
  vi.useRealTimers()
})

describe('BenchScreen: a return after the person stopped the recording and left at once', () => {
  it('follows the first good read: no ended line, the header reads Record', async () => {
    await bskrVisitedAndLeft([bskrSession({ recording: BSKR_RECORDING })], bskrStopsInHeader)
    bskrWire.list = () => [bskrSession()]

    render(<BenchScreen />)
    await bskrPass(0)
    await waitFor(() => expect(bskrRecordIdle()).not.toBeNull())
    await bskrPass(BSKR_SETTLED_MS)
    expect(bskrSlotText()).not.toBe(BENCH_COPY.record.ended.completed)
    expect(screen.queryByText(BENCH_COPY.record.ended.completed)).toBeNull()
  })

  it('does not guard Record: a press right after the first good read records', async () => {
    await bskrVisitedAndLeft([bskrSession({ recording: BSKR_RECORDING })], bskrStopsInHeader)
    bskrWire.list = () => [bskrSession()]

    render(<BenchScreen />)
    await bskrPass(0)
    const record = await waitFor(() => {
      const button = bskrRecordIdle()
      if (button === null) throw new Error('no Record')
      return button
    })
    fireEvent.click(record)
    await waitFor(() => expect(bskrPosts(BSKR_RUNS_PATH)).toHaveLength(1))
  })
})

describe('BenchScreen: the first good read of a return shows a recording the kept list did not', () => {
  it('takes it as found: the finding tags are not reset, REC shows', async () => {
    await bskrVisitedAndLeft([bskrSession()])
    bskrWire.list = () => [bskrSession({ recording: BSKR_RECORDING })]
    const reset = vi.spyOn(useBenchFindingFocusStore.getState(), 'resetScope')

    render(<BenchScreen />)
    await bskrPass(0)
    await waitFor(() => expect(bskrRec()).not.toBeNull())
    await bskrPass(1_000)
    expect(reset).not.toHaveBeenCalled()
    reset.mockRestore()
  })
})

describe('BenchScreen: acting before the first good read of a return', () => {
  it('posts the start of an add the kept list says is carried', async () => {
    const carriesBoth = bskrSession({
      part_ids: [BSKR_IMU, BSKR_ELBOW],
      device_ids: ['usb/imu', 'usb/elbow']
    })
    await bskrVisitedAndLeft([carriesBoth])
    bskrWire.list = bskrHangs

    render(<BenchScreen />)
    await bskrPass(0)
    await screen.findByRole('button', { name: 'imu' })
    fireEvent.click(document.querySelector<HTMLElement>('.bench-header__add') as HTMLElement)
    const menu = await screen.findByRole('dialog', { name: BENCH_COPY.menu.title })
    fireEvent.click(await within(menu).findByRole('button', { name: 'Add', description: 'elbow' }))
    await waitFor(() =>
      expect(bskrPosts(BSKR_SESSIONS_PATH)).toEqual([
        { mode: 'real', config: { provider: 'parts', part_ids: [BSKR_ELBOW] } }
      ])
    )
  })

  it('feeds the camera host sessionsRead false until the first good read answers', async () => {
    await bskrVisitedAndLeft([bskrSession()])
    let answer: (sessions: BenchSession[]) => void = () => undefined
    const first = new Promise<BenchSession[]>((resolve) => (answer = resolve))
    bskrWire.list = () => first

    render(<BenchScreen />)
    await bskrPass(0)
    await screen.findByRole('button', { name: 'imu' })
    await waitFor(() => expect(useCameraHostStore.getState().feed).not.toBeNull())
    expect(useCameraHostStore.getState().feed?.sessionsRead).toBe(false)

    await act(async () => answer([bskrSession()]))
    await waitFor(() => expect(useCameraHostStore.getState().feed?.sessionsRead).toBe(true))
  })
})
