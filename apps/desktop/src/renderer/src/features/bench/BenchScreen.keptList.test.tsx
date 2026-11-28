// SOLUSDEV-330 P5b round 2, R5 (live pass 6 D15, decision 35): the last good session list survives
// leaving the Live Bench. A return while the list read fails shows the kept list at once: the
// header's label, the windows that depend on the list (Topology, Data check), the Record
// control's REC state and the stale line, counted from the kept read's own time. A return whose
// first read is in flight shows no stale line; a return after a 403 starts from nothing. The
// client is mocked at `api.request`; the sockets and the camera's capture are stand-ins.
import { act, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../lib/api/client'
import { ApiError } from '../../lib/api/envelope.types'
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
const bsklChat = vi.hoisted(() => ({
  streaming: false,
  sendBenchNotice: vi.fn(async (): Promise<boolean> => true)
}))
vi.mock('../sol/useSolChat', () => ({ useSolChat: (): SolChat => bsklChat as unknown as SolChat }))
vi.mock('./benchStream', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./benchStream')>()),
  connectBenchStream: (options: { receive: (devices: never[]) => void }) => {
    queueMicrotask(() => options.receive([]))
    return () => undefined
  }
}))

const bsklRequest = vi.mocked(api.request)
const bsklPage = vi.mocked(api.requestPage)

const bsklId = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const BSKL_PROJECT = 'p1'
const BSKL_IMU = bsklId(11)
const BSKL_SESSION = bsklId(100)
const BSKL_RUN = bsklId(200)
const BSKL_SESSIONS_PATH = `/projects/${BSKL_PROJECT}/bench/sessions`
const BSKL_RUNS_PATH = `/projects/${BSKL_PROJECT}/bench/runs`
/** Off the page this long before the return. */
const BSKL_AWAY_MS = 25_000
const BSKL_STALE_LINE = /^Reconnecting · last update (\d+) s ago$/

const BSKL_VIEW = {
  entity_id: BSKL_IMU,
  name: 'imu',
  model: null,
  root_id: BSKL_IMU,
  robot_id: null,
  robot_name: null,
  robot_in_graph: null,
  in_graph: false,
  plain: false,
  device_keys: ['usb/imu'],
  channels: [
    {
      name: 'imu.value',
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
} as unknown as PartView

const BSKL_STARTED = new Date().toISOString()
const BSKL_RECORDED: BenchSession = {
  id: BSKL_SESSION,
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
  subject: { kind: 'part', root_id: BSKL_IMU, name: 'imu', part_ids: [] },
  part_ids: [BSKL_IMU],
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
  recording: { run_id: BSKL_RUN, started_at: BSKL_STARTED }
}
const BSKL_RUNNING = {
  id: BSKL_RUN,
  robot_id: null,
  session_id: BSKL_SESSION,
  name: 'imu',
  origin: 'live',
  status: 'running',
  started_at: BSKL_STARTED,
  ended_at: null,
  packet_count: 1,
  drop_count: 0,
  artifact_id: null
}

/** How a read of the session list answers: the list, a failure, or never. */
let bsklList: 'answers' | 'hangs' | Error

function bsklAnswer(path: string): unknown {
  if (path.includes('/bench/part-views')) return { parts: [BSKL_VIEW], complete: true }
  if (path.startsWith(BSKL_RUNS_PATH))
    return path.includes('/bench/runs?') ? { runs: [BSKL_RUNNING], next_cursor: null } : []
  if (path === BSKL_SESSIONS_PATH) {
    if (bsklList === 'hangs') return new Promise(() => undefined)
    if (bsklList instanceof Error) throw bsklList
    return [BSKL_RECORDED]
  }
  if (path.startsWith(BSKL_SESSIONS_PATH))
    return { session_id: path.split('/').at(-2), parts: [], assessed_at: null, truncated: false }
  if (path.includes('/bench/telemetry-devices')) return { device_ids: [] }
  if (path.includes('/bench/device-recent')) return { devices: [] }
  return []
}

const bsklPass = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
function bsklStaleSeconds(): number | null {
  const text = document.querySelector('.bench-header__message-text')?.textContent ?? ''
  const match = BSKL_STALE_LINE.exec(text)
  return match === null ? null : Number(match[1])
}
const bsklRegion = (name: string): HTMLElement | null => screen.queryByRole('region', { name })
const bsklRec = (): HTMLElement | null => screen.queryByRole('button', { name: /^REC / })

/** A visit whose list read answered, then a leave of the page and BSKL_AWAY_MS away. */
async function bsklVisitedAndLeft(): Promise<void> {
  useWorkspaceStore.setState({ linked: true, project: { id: BSKL_PROJECT, name: 'Rover MK2' } })
  useBenchLayoutStore.getState().addItems([{ id: BSKL_IMU, kind: 'part' }], 'menu')
  const visit = render(<BenchScreen />)
  await bsklPass(0)
  await screen.findByRole('button', { name: /^REC / })
  await screen.findByRole('region', { name: BENCH_COPY.window.titles.topology })
  await screen.findByRole('region', { name: BENCH_COPY.window.titles.datacheck })
  visit.unmount()
  await bsklPass(BSKL_AWAY_MS)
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
  useBenchLayoutStore.getState().open({ email: null, projectId: BSKL_PROJECT })
  bsklList = 'answers'
  bsklRequest.mockImplementation(async (path: string) => bsklAnswer(path) as never)
  bsklPage.mockImplementation(
    async () => ({ data: [], meta: { has_next: false, next_cursor: null } }) as never
  )
})

afterEach(() => {
  useAuthStore.setState({ accessToken: null })
  vi.useRealTimers()
})

describe('BenchScreen: a return to the page while the list read fails', () => {
  it('shows the kept list at once: the label, Topology, Data check, REC and the stale line', async () => {
    await bsklVisitedAndLeft()
    bsklList = new Error('Failed to fetch')

    render(<BenchScreen />)
    await bsklPass(0)
    expect(screen.getByRole('button', { name: 'imu' })).toBeInTheDocument()
    expect(bsklRegion(BENCH_COPY.window.titles.topology)).not.toBeNull()
    expect(bsklRegion(BENCH_COPY.window.titles.datacheck)).not.toBeNull()
    expect(bsklRec()).not.toBeNull()
    expect(screen.queryByRole('button', { name: BENCH_COPY.record.idle })).toBeNull()
    await waitFor(() => expect(bsklStaleSeconds()).not.toBeNull())
    // Counted from the kept read's own time, not from the return.
    expect(bsklStaleSeconds()).toBeGreaterThanOrEqual(BSKL_AWAY_MS / 1_000)
  })

  it('shows the kept list and no stale line while the first read is in flight', async () => {
    await bsklVisitedAndLeft()
    bsklList = 'hangs'

    render(<BenchScreen />)
    await bsklPass(0)
    expect(screen.getByRole('button', { name: 'imu' })).toBeInTheDocument()
    expect(bsklRec()).not.toBeNull()
    await bsklPass(3_000)
    expect(bsklStaleSeconds()).toBeNull()
  })

  it('starts from nothing after a 403', async () => {
    await bsklVisitedAndLeft()
    bsklList = new ApiError(403, 'forbidden', 'You are not a member of this project.')
    const refused = render(<BenchScreen />)
    await bsklPass(0)
    await waitFor(() => expect(bsklRegion(BENCH_COPY.window.titles.topology)).toBeNull())
    refused.unmount()

    bsklList = new Error('Failed to fetch')
    render(<BenchScreen />)
    await bsklPass(0)
    expect(screen.queryByRole('button', { name: 'imu' })).toBeNull()
    expect(bsklRec()).toBeNull()
    expect(bsklStaleSeconds()).toBeNull()
  })
})
