// SOLUSDEV-330 P5 review, ruling D1.1 (entries 1, 5): one camera host runs outside the switch
// between the grid and a session view (the shell's since P5B-08, fed by the bench), so a camera's capture (the stream
// hook) is not the window's. Opening a session view and coming back, or one camera becoming
// two and back, never stops it and never opens it again; a pick held in memory survives the
// regrouping; a camera taken off the bench stops its own capture only. The client is mocked at
// `api.request`; the stream hook is a stand-in that counts its mounts and unmounts per part.
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../lib/api/client'
import type { BenchSession } from '../../lib/api/resources'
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
import { ShellCameraHost } from './media/ShellCameraHost'
import type { CameraStreamInput, CameraStreamState } from './media/useCameraStream'
import { ACTIVE_SESSIONS_POLL_MS } from './useActiveBenchSessions'

vi.mock('../../lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/client')>()),
  api: { request: vi.fn(), requestPage: vi.fn() }
}))
const chat = vi.hoisted(() => ({
  streaming: false,
  sendBenchNotice: vi.fn(async (): Promise<boolean> => true)
}))
vi.mock('../sol/useSolChat', () => ({ useSolChat: (): SolChat => chat as unknown as SolChat }))

/** Each part's capture: when its stream hook mounted and unmounted, and what it was asked. */
const captures = vi.hoisted(() => ({
  mounted: [] as string[],
  unmounted: [] as string[],
  asked: [] as { partId: string; deviceId: string | null; sessionId: string | null }[]
}))
vi.mock('./media/useCameraStream', async (importOriginal) => {
  const { useEffect } = await import('react')
  const actual = await importOriginal<typeof import('./media/useCameraStream')>()
  return {
    ...actual,
    useCameraStream: (input: CameraStreamInput): CameraStreamState => {
      const partId = input.part.entity_id
      captures.asked.push({ partId, deviceId: input.deviceId, sessionId: input.sessionId })
      useEffect(() => {
        captures.mounted.push(partId)
        return () => {
          captures.unmounted.push(partId)
        }
      }, [partId])
      return {
        stream: null,
        phase: input.deviceId === null ? 'no_pick' : 'live',
        link: null,
        fps: null,
        width: null,
        height: null,
        behindMs: null,
        lastFrameAt: null,
        recording: false,
        encoderFailed: false
      }
    }
  }
})

const requestMock = vi.mocked(api.request)
const pageMock = vi.mocked(api.requestPage)

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = 'p1'
const CAM_A = uuid(31)
const CAM_B = uuid(32)
const CAM_SESSION = uuid(130)
const RUN_ID = uuid(230)
const SESSIONS_PATH = `/projects/${PROJECT}/bench/sessions`
const { camera } = BENCH_COPY

const camView = (id: string, name: string): PartView => ({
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
      name: 'frame',
      unit: null,
      display: 'video',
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
})

const CAM_SESSION_ROW: BenchSession = {
  id: CAM_SESSION,
  mode: 'real',
  provider: 'local_media',
  status: 'active',
  link: 'streaming',
  label: 'front_cam',
  created_at: '2026-11-18T10:00:00Z',
  ended_at: null,
  device: null,
  device_ids: ['usb/front_cam'],
  counts: { ingested: 1, unresolved: 0 },
  last_summary: null,
  subject: { kind: 'part', root_id: CAM_A, name: 'front_cam', part_ids: [CAM_A] },
  part_ids: [CAM_A],
  links: [],
  mine: true,
  started_via: 'bench',
  recording: null
}

const RUN = {
  id: RUN_ID,
  robot_id: null,
  session_id: CAM_SESSION,
  name: 'pick and place',
  origin: 'live',
  status: 'completed',
  started_at: new Date(Date.now() - 180_000).toISOString(),
  ended_at: new Date().toISOString(),
  packet_count: 1,
  drop_count: 0,
  artifact_id: null
}
const MANIFEST = {
  schema_version: 1,
  robot_id: null,
  started_at: RUN.started_at,
  packets: [],
  sensors: [],
  parts: [],
  snapshots: []
}

type RequestOptions = { method?: string; body?: unknown } | undefined

function camRunsAnswer(path: string): unknown {
  if (path.includes('/bench/runs?')) return { runs: [RUN], next_cursor: null }
  if (path.endsWith('/findings')) return { findings: [], insufficient: [] }
  return { summary: RUN, manifest: MANIFEST }
}

function camAnswer(path: string, options: RequestOptions): unknown {
  if (path.includes('/bench/part-views'))
    return { parts: [camView(CAM_A, 'front_cam'), camView(CAM_B, 'rear_cam')], complete: true }
  if (path === SESSIONS_PATH)
    return options?.method === 'POST' ? CAM_SESSION_ROW : [CAM_SESSION_ROW]
  if (path.endsWith('/checks'))
    return { session_id: path.split('/').at(-2), parts: [], assessed_at: null, truncated: false }
  if (path.includes('/bench/runs')) return camRunsAnswer(path)
  if (path.includes('/bench/telemetry-devices')) return { device_ids: [] }
  if (path.includes('/bench/device-recent')) return { devices: [] }
  return []
}

const settled = (): Promise<void> =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0))
  })

/** The bench page as the app shows it: the shell's camera host beside the bench screen (P5B-08). */
const BenchShown = (): React.JSX.Element => (
  <>
    <ShellCameraHost />
    <BenchScreen />
  </>
)

const onBenchNow = (id: string): void => {
  act(() => {
    useBenchLayoutStore.getState().addItems([{ id, kind: 'part' }], 'menu')
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  captures.mounted.length = 0
  captures.unmounted.length = 0
  captures.asked.length = 0
  useWorkspaceStore.getState().reset()
  useShellStore.getState().reset()
  useSolSidebarStore.getState().reset()
  useBenchFindingFocusStore.getState().resetScope()
  useCameraStreamStore.setState({ entries: {} })
  useCameraHostStore.getState().reset()
  benchSampleRing.reset()
  useBenchLayoutStore.getState().open({ email: null, projectId: 'reset' })
  useBenchLayoutStore.getState().open({ email: null, projectId: PROJECT })
  useWorkspaceStore.setState({ linked: true, project: { id: PROJECT, name: 'Rover MK2' } })
  requestMock.mockImplementation(
    async (path: string, options?: unknown) => camAnswer(path, options as RequestOptions) as never
  )
  pageMock.mockImplementation(
    async () => ({ data: [], meta: { has_next: false, next_cursor: null } }) as never
  )
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: {
      enumerateDevices: async () => [
        { kind: 'videoinput', deviceId: 'cam-front', label: 'USB camera', groupId: 'g' }
      ]
    }
  })
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('BenchScreen: the camera host', () => {
  it('opening a session view and going back to live keeps the capture and its session', async () => {
    onBenchNow(CAM_A)
    render(<BenchShown />)
    await screen.findByRole('region', { name: 'front_cam' })
    await settled()
    expect(captures.asked.at(-1)).toMatchObject({ partId: CAM_A, sessionId: CAM_SESSION })

    fireEvent.click(await screen.findByRole('button', { name: /^pick and place/ }))
    await screen.findByRole('region', { name: 'pick and place' })
    expect(screen.queryByRole('region', { name: 'front_cam' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: BENCH_COPY.sessions.backToLive }))
    await screen.findByRole('region', { name: 'front_cam' })
    await settled()

    expect(captures.mounted).toEqual([CAM_A])
    expect(captures.unmounted).toEqual([])
  })

  it('one camera to two and back keeps the first capture; the second stops when taken off', async () => {
    onBenchNow(CAM_A)
    render(<BenchShown />)
    await screen.findByRole('region', { name: 'front_cam' })
    onBenchNow(CAM_B)
    await screen.findByRole('region', { name: camera.group(2) })
    act(() => useBenchLayoutStore.getState().removeItem(CAM_B))
    await screen.findByRole('region', { name: 'front_cam' })
    await settled()

    expect(captures.mounted).toEqual([CAM_A, CAM_B])
    expect(captures.unmounted).toEqual([CAM_B])
  })

  // Round 3, ruling C3.1 (T3): a failed read of the session list is not "no session".
  it('a failed read of the session list keeps the camera on its session', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onBenchNow(CAM_A)
    render(<BenchShown />)
    await screen.findByRole('region', { name: 'front_cam' })
    await settled()
    expect(captures.asked.at(-1)).toMatchObject({ partId: CAM_A, sessionId: CAM_SESSION })

    requestMock.mockImplementation(async (path: string, options?: unknown) => {
      if (path === SESSIONS_PATH) throw new Error('the sessions read timed out')
      return camAnswer(path, options as RequestOptions) as never
    })
    await act(() => vi.advanceTimersByTimeAsync(ACTIVE_SESSIONS_POLL_MS + 100))
    await settled()
    vi.useRealTimers()

    expect(requestMock.mock.calls.filter(([path]) => path === SESSIONS_PATH).length).toBe(2)
    expect(captures.asked.at(-1)).toMatchObject({ partId: CAM_A, sessionId: CAM_SESSION })
    expect(captures.unmounted).toEqual([])
  })

  it('a pick held in memory (no email) survives one camera becoming two', async () => {
    onBenchNow(CAM_A)
    render(<BenchShown />)
    const lone = await screen.findByRole('region', { name: 'front_cam' })
    fireEvent.click(await within(lone).findByRole('button', { name: camera.pickButton }))
    await settled()
    expect(captures.asked.at(-1)).toMatchObject({ partId: CAM_A, deviceId: 'cam-front' })

    onBenchNow(CAM_B)
    await screen.findByRole('region', { name: camera.group(2) })
    const tile = document.querySelector<HTMLElement>(`[data-bench-tile="${CAM_A}"]`)
    expect(tile).toHaveTextContent(camera.picked('USB camera'))
    const askedA = captures.asked.filter((asked) => asked.partId === CAM_A)
    expect(askedA.at(-1)?.deviceId).toBe('cam-front')
  })
})

// Round 4, ruling E2.1: this screen's own start laid over an unread list is no read list. For
// two reads after a start the merged list names only what was started; a failed read then keeps
// every other camera on its session (no null, no detach, no 1000).
const REAR_SESSION_ROW: BenchSession = {
  ...CAM_SESSION_ROW,
  id: uuid(131),
  label: 'rear_cam',
  device_ids: ['usb/rear_cam'],
  subject: { kind: 'part', root_id: CAM_B, name: 'rear_cam', part_ids: [CAM_B] },
  part_ids: [CAM_B]
}

/** The start of the rear camera is answered; every read of the session list fails. */
function camReadsFail(): void {
  requestMock.mockImplementation(async (path: string, options?: unknown) => {
    const post = (options as RequestOptions)?.method === 'POST'
    if (path === SESSIONS_PATH && post) return REAR_SESSION_ROW as never
    if (path === SESSIONS_PATH) throw new Error('the sessions read timed out')
    return camAnswer(path, options as RequestOptions) as never
  })
}

async function addRearFromMenu(): Promise<void> {
  fireEvent.click(document.querySelector<HTMLElement>('.bench-header__add') as HTMLElement)
  const menu = await screen.findByRole('dialog', { name: BENCH_COPY.menu.title })
  fireEvent.click(await within(menu).findByRole('button', { name: 'Add', description: 'rear_cam' }))
  await screen.findByRole('region', { name: camera.group(2) })
  await settled()
}

describe('BenchScreen: the camera host and this screen’s own start', () => {
  it('a failed read just after another camera started keeps the first camera on its session', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onBenchNow(CAM_A)
    render(<BenchShown />)
    await screen.findByRole('region', { name: 'front_cam' })
    await settled()
    expect(captures.asked.at(-1)).toMatchObject({ partId: CAM_A, sessionId: CAM_SESSION })
    const before = captures.asked.length

    camReadsFail()
    await addRearFromMenu()
    const askedB = captures.asked.filter((asked) => asked.partId === CAM_B)
    expect(askedB.at(-1)?.sessionId).toBe(REAR_SESSION_ROW.id)
    await act(() => vi.advanceTimersByTimeAsync(ACTIVE_SESSIONS_POLL_MS + 100))
    await settled()
    vi.useRealTimers()

    const reads = requestMock.mock.calls.filter(
      ([path, options]) => path === SESSIONS_PATH && (options as RequestOptions)?.method !== 'POST'
    )
    expect(reads.length).toBe(2)
    // From the start on, the first camera is asked with its own session every time, never null.
    const askedA = captures.asked.slice(before).filter((asked) => asked.partId === CAM_A)
    expect(askedA.length).toBeGreaterThan(0)
    expect(askedA.every((asked) => asked.sessionId === CAM_SESSION)).toBe(true)
    expect(captures.unmounted).toEqual([])
  })
})
