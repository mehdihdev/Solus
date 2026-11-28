// SOLUSDEV-330 P5B-08 (spec 1.5, decision 32): the bench screen feeds the shell's camera host
// while shown. Leaving the page while the camera's session records keeps its capture (the stream
// hook never unmounts, so nothing opens again on return); leaving with no recording stops it as
// before; a project change to an empty bench keeps the new bench's feed. The client is mocked at
// `api.request`; the stream hook is a stand-in that counts its mounts and unmounts per part.
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../lib/api/client'
import { ApiError } from '../../lib/api/envelope.types'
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
import { useCameraOnAwayTitle } from './media/cameraAwayTitle'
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

/** Each part's capture: when its stream hook mounted and unmounted. */
const captures = vi.hoisted(() => ({ mounted: [] as string[], unmounted: [] as string[] }))
vi.mock('./media/useCameraStream', async (importOriginal) => {
  const { useEffect } = await import('react')
  const actual = await importOriginal<typeof import('./media/useCameraStream')>()
  return {
    ...actual,
    useCameraStream: (input: CameraStreamInput): CameraStreamState => {
      const partId = input.part.entity_id
      useEffect(() => {
        captures.mounted.push(partId)
        return () => {
          captures.unmounted.push(partId)
        }
      }, [partId])
      const live = input.deviceId !== null
      return {
        stream: null,
        phase: live ? 'live' : 'no_pick',
        link: live && input.sessionId !== null ? 'open' : null,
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
const CAM_A = uuid(41)
const CAM_SESSION = uuid(140)
const SESSIONS_PATH = `/projects/${PROJECT}/bench/sessions`
const { camera } = BENCH_COPY

const bsacView = (id: string, name: string): PartView => ({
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

const bsacSession = (recording: boolean): BenchSession => ({
  id: CAM_SESSION,
  mode: 'real',
  provider: 'local_media',
  status: 'active',
  link: 'streaming',
  label: 'front_cam',
  created_at: '2026-11-22T10:00:00Z',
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
  recording: recording ? { run_id: uuid(240), started_at: '2026-11-22T10:01:00Z' } : null
})

/** What the server answers; `wire.recording` says whether the camera's session records, and
 *  `wire.listDown` makes every read of the session list fail with a 500. */
const wire = { recording: true, listDown: false }

function bsacAnswer(path: string): unknown {
  if (path.includes('/bench/part-views'))
    return { parts: [bsacView(CAM_A, 'front_cam')], complete: true }
  if (path === SESSIONS_PATH && wire.listDown)
    throw new ApiError(500, 'internal', 'The service failed.')
  if (path === SESSIONS_PATH) return [bsacSession(wire.recording)]
  if (path.endsWith('/checks'))
    return { session_id: path.split('/').at(-2), parts: [], assessed_at: null, truncated: false }
  if (path.includes('/bench/runs?')) return { runs: [], next_cursor: null }
  if (path.includes('/bench/telemetry-devices')) return { device_ids: [] }
  if (path.includes('/bench/device-recent')) return { devices: [] }
  return []
}

const settled = (): Promise<void> =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0))
  })

/** The rail's words for the cameras on off the page, as the shell reads them. */
function BsacMark(): React.JSX.Element {
  return <span data-testid="bsac-mark">{useCameraOnAwayTitle() ?? 'none'}</span>
}

/** The shell's host and the rail's mark, and the bench screen while the page is shown. */
const bsacApp = (shown: boolean): React.JSX.Element => (
  <>
    <ShellCameraHost />
    <BsacMark />
    {shown && <BenchScreen />}
  </>
)
const bsacMark = (): string | null => screen.getByTestId('bsac-mark').textContent
const bsacPass = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })

/** The front camera on the bench, picked, its capture live on its session. */
async function bsacOnBench(): Promise<ReturnType<typeof render>> {
  act(() => useBenchLayoutStore.getState().addItems([{ id: CAM_A, kind: 'part' }], 'menu'))
  const view = render(bsacApp(true))
  const region = await screen.findByRole('region', { name: 'front_cam' })
  fireEvent.click(await within(region).findByRole('button', { name: camera.pickButton }))
  await settled()
  return view
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  wire.recording = true
  wire.listDown = false
  captures.mounted.length = 0
  captures.unmounted.length = 0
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
  requestMock.mockImplementation(async (path: string) => bsacAnswer(path) as never)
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

describe('BenchScreen: the camera off the page (decision 32)', () => {
  it('leaving while its session records keeps the capture; back, the same capture and pick', async () => {
    const view = await bsacOnBench()
    expect(captures.mounted).toEqual([CAM_A])

    view.rerender(bsacApp(false))
    await settled()
    expect(captures.unmounted).toEqual([])
    expect([...useCameraHostStore.getState().kept]).toEqual([[CAM_A, CAM_SESSION]])

    view.rerender(bsacApp(true))
    await screen.findByRole('region', { name: 'front_cam' })
    await settled()
    expect(captures.mounted).toEqual([CAM_A])
    expect(captures.unmounted).toEqual([])
    expect(screen.getByText(camera.picked('USB camera'))).toBeInTheDocument()
    expect(useCameraHostStore.getState().onPage).toBe(true)
  })

  // Round 1, R2 ruling 1: while the list is stale, `known` no longer names the camera's session;
  // the keep rule reads it from the camera's runner, and the recording from the list shown.
  it('leaving while the list is stale keeps the recorded camera until a good away read', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const view = await bsacOnBench()
    wire.listDown = true
    await bsacPass(ACTIVE_SESSIONS_POLL_MS + 100)
    expect(await screen.findByText(/^Reconnecting · last update \d+ s ago$/)).toBeInTheDocument()

    view.rerender(bsacApp(false))
    await settled()
    expect(captures.unmounted).toEqual([])
    expect([...useCameraHostStore.getState().kept]).toEqual([[CAM_A, CAM_SESSION]])
    expect(bsacMark()).toBe(camera.onAway(1))

    await bsacPass(ACTIVE_SESSIONS_POLL_MS)
    expect(captures.unmounted).toEqual([])
    expect(captures.mounted).toEqual([CAM_A])

    wire.listDown = false
    wire.recording = false
    await bsacPass(ACTIVE_SESSIONS_POLL_MS)
    expect(captures.unmounted).toEqual([CAM_A])
    expect(bsacMark()).toBe('none')
  })

  it('leaving with no recording stops the capture, as before', async () => {
    wire.recording = false
    const view = await bsacOnBench()
    view.rerender(bsacApp(false))
    await settled()
    expect(captures.unmounted).toEqual([CAM_A])
    expect(useCameraHostStore.getState().kept.size).toBe(0)
  })

  it('a project change to an empty bench stops the camera and keeps the new bench’s feed', async () => {
    await bsacOnBench()
    act(() => useWorkspaceStore.setState({ project: { id: 'p2', name: 'Strider' } }))
    await settled()
    await settled()
    expect(captures.unmounted).toEqual([CAM_A])
    const host = useCameraHostStore.getState()
    expect(host.feed?.projectId).toBe('p2')
    expect(host.onPage).toBe(true)
    expect(host.kept.size).toBe(0)
  })
})
