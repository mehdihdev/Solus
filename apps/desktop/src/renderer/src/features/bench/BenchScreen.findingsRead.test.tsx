// SOLUSDEV-330 P2 fixes R7: the bench's findings read as the screen wires it (live-bench.md §10,
// Appendix D). Entry 701: a part that joins a robot already read is read afresh, and what that
// read brings open on the part is its starting state, never a finding notice. Entry 702: the
// header's findings list stays open through the data events of a live bench (data that goes
// stale, a findings read that lands with the same findings, a device the realtime source drops, a
// notice SOL is told). The client is mocked at `api.request`; the realtime source and SOL's chat
// are stubs.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../lib/api/client'
import type { Finding } from '../../lib/api/findings'
import type { BenchDeviceRecent, BenchSession } from '../../lib/api/resources'
import { useAuthStore } from '../../store/authStore'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { findingsLiveKey } from '../graph/useFindings'
import { workspaceSessionGeneration } from '../graph/workspaceSession'
import { bumpLive } from '../live/testBump'
import { useSolSidebarStore } from '../sol/sidebar/solSidebarStore'
import type { SolChat } from '../sol/useSolChat'
import { useShellStore } from '../workspace/shellStore'
import type { BenchRealtimeData } from './BenchRealtime'
import { BenchScreen } from './BenchScreen'
import { BENCH_COPY } from './benchCopy.constants'
import type { PartView } from './benchScreen.types'
import { benchSampleRing } from './data/benchSampleRing'
import { useBenchFindingFocusStore } from './findings/benchFindingFocusStore'
import { useBenchLayoutStore } from './layout/benchLayoutStore'

vi.mock('../../lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/client')>()),
  api: { request: vi.fn(), requestPage: vi.fn() }
}))
const chat = vi.hoisted(() => ({
  streaming: false,
  sendBenchNotice: vi.fn(async (): Promise<boolean> => true)
}))
vi.mock('../sol/useSolChat', () => ({ useSolChat: (): SolChat => chat as unknown as SolChat }))
// The one realtime source: ready, its devices set by the test (and re-read when they change).
const stream = vi.hoisted(() => {
  const listeners = new Set<() => void>()
  return {
    devices: [] as unknown[],
    subscribe: (listener: () => void): (() => void) => {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    set(devices: unknown[]): void {
      stream.devices = devices
      listeners.forEach((listener) => listener())
    }
  }
})
vi.mock('./BenchRealtime', async (importOriginal) => {
  const { useSyncExternalStore } = await import('react')
  return {
    ...(await importOriginal<typeof import('./BenchRealtime')>()),
    useBenchRealtime: (project: string): BenchRealtimeData => ({
      project,
      ready: true,
      blocked: false,
      clock: 0,
      devices: useSyncExternalStore(stream.subscribe, () => stream.devices) as BenchDeviceRecent[],
      receivedAt: 0,
      focused: null,
      events: [],
      eventsFailed: false
    })
  }
})

const requestMock = vi.mocked(api.request)
const pageMock = vi.mocked(api.requestPage)

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = 'p1'
const ROBOT = uuid(1)
const SERVO1 = uuid(2)
const SERVO3 = uuid(3)
const SESSIONS_PATH = `/projects/${PROJECT}/bench/sessions`

const servoView = (id: string, name: string): PartView =>
  ({
    entity_id: id,
    name,
    model: null,
    root_id: ROBOT,
    robot_id: ROBOT,
    robot_name: 'Fake arm',
    robot_in_graph: true,
    in_graph: true,
    plain: false,
    device_keys: [`usb/${name}`],
    channels: [
      {
        name: `${name}.load`,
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

const finding = (id: number, partId: string, headline: string): Finding => ({
  id: uuid(id),
  rule_id: 'current_over_rating',
  severity: 'critical',
  source: 'observer',
  status: 'open',
  headline,
  explanation: '',
  detail: null,
  robot_id: ROBOT,
  subjects: [partId],
  evidence: {},
  count: 1,
  first_seen: '2026-11-19T10:00:00+00:00',
  last_seen: '2026-11-19T10:00:00+00:00',
  matrix_cell: null,
  domain: 'electrical',
  dismissed_until: null,
  created_at: '',
  updated_at: ''
})
const ON_SERVO1 = finding(300, SERVO1, 'servo 1 draws 1.6 A against a 1.2 A rating')
const ON_SERVO3 = finding(301, SERVO3, 'servo 3 is over its temperature limit')
const LATER = finding(302, SERVO3, 'servo 3 stalled')

/** The person's live connection to servo 1. */
const SERVO1_SESSION: BenchSession = {
  id: uuid(100),
  mode: 'real',
  provider: 'parts',
  status: 'active',
  link: 'streaming',
  label: 'servo1',
  created_at: '2026-11-19T10:00:00Z',
  ended_at: null,
  device: null,
  device_ids: ['usb/servo1'],
  counts: { ingested: 1, unresolved: 0 },
  last_summary: null,
  subject: { kind: 'parts', root_id: ROBOT, name: 'Fake arm', part_ids: [SERVO1] },
  part_ids: [SERVO1],
  links: [],
  mine: true,
  started_via: 'bench',
  recording: null
}

let findings: Finding[] = []
let sessions: BenchSession[] = []

function answer(path: string): unknown {
  if (path.includes('/bench/part-views'))
    return { parts: [servoView(SERVO1, 'servo1'), servoView(SERVO3, 'servo3')], complete: true }
  if (path === SESSIONS_PATH) return sessions
  if (path.startsWith(SESSIONS_PATH))
    return { session_id: path.split('/').at(-2), parts: [], assessed_at: null, truncated: false }
  if (path.includes('/bench/runs?')) return { runs: [], next_cursor: null }
  if (path.includes('/bench/telemetry-devices')) return { device_ids: [] }
  return []
}

const pass = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
const told = (): unknown[][] => chat.sendBenchNotice.mock.calls.map((call) => [...call].slice(0, 2))
const statusChip = (): string =>
  document.querySelector('.bench-status-chip')?.textContent ?? 'no status chip'
const listOpen = (): boolean =>
  screen.queryByRole('dialog', { name: BENCH_COPY.findings.listTitle }) !== null

/** The person's bench with servo 1 of the fake arm on it, its findings read. */
async function benchWithServo1(): Promise<void> {
  useWorkspaceStore.setState({ linked: true, project: { id: PROJECT, name: 'Rover MK2' } })
  useBenchLayoutStore.getState().addItems([{ id: SERVO1, kind: 'part' }], 'menu')
  render(<BenchScreen />)
  await waitFor(() => expect(pageMock).toHaveBeenCalled())
  await pass(60_000)
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.useFakeTimers({ shouldAdvanceTime: true })
  localStorage.clear()
  findings = []
  sessions = []
  stream.devices = []
  useWorkspaceStore.getState().reset()
  useShellStore.getState().reset()
  useSolSidebarStore.getState().reset()
  useSolSidebarStore.getState().setOpen(true)
  useBenchFindingFocusStore.getState().resetScope()
  benchSampleRing.reset()
  useBenchLayoutStore.getState().open({ email: null, projectId: 'reset' })
  useBenchLayoutStore.getState().open({ email: null, projectId: PROJECT })
  requestMock.mockImplementation(async (path: string) => answer(path) as never)
  pageMock.mockImplementation(
    async () => ({ data: findings, meta: { has_next: false, next_cursor: null } }) as never
  )
})

afterEach(() => {
  vi.useRealTimers()
})

describe('BenchScreen: a part that joins a robot already read (entry 701)', () => {
  it('reads the robot again, tells no finding open on the part, then tells a later one', async () => {
    await benchWithServo1()
    const reads = pageMock.mock.calls.length
    chat.sendBenchNotice.mockClear()

    // A finding is raised on servo 3 just before the person adds it.
    findings = [ON_SERVO3]
    act(() => useBenchLayoutStore.getState().addItems([{ id: SERVO3, kind: 'part' }], 'menu'))
    await waitFor(() => expect(pageMock.mock.calls.length).toBeGreaterThan(reads))
    await pass(60_000)
    expect(told()).toEqual([['added', SERVO3]])

    findings = [ON_SERVO3, LATER]
    await bumpLive(findingsLiveKey(PROJECT))
    await pass(60_000)
    expect(told()).toEqual([
      ['added', SERVO3],
      ['finding', LATER.id]
    ])
  })
})

describe('BenchScreen: a robot made whole with no new part (entry 801)', () => {
  it('reads the robot again, so its first robot-level finding after that is told', async () => {
    useWorkspaceStore.setState({ linked: true, project: { id: PROJECT, name: 'Rover MK2' } })
    useBenchLayoutStore
      .getState()
      .addItems([{ id: ROBOT, kind: 'robot', part_ids: [SERVO1, SERVO3] }], 'menu')
    render(<BenchScreen />)
    await waitFor(() => expect(pageMock).toHaveBeenCalled())
    await pass(60_000)

    // The whole robot is added: every part was on the bench already.
    act(() => useBenchLayoutStore.getState().addItems([{ id: ROBOT, kind: 'robot' }], 'menu'))
    await pass(60_000)
    chat.sendBenchNotice.mockClear()

    const onRobot = { ...finding(303, ROBOT, 'the fake arm browns out'), subjects: [ROBOT] }
    findings = [onRobot]
    await bumpLive(findingsLiveKey(PROJECT))
    await pass(60_000)
    expect(told()).toContainEqual(['finding', onRobot.id])
  })
})

describe('BenchScreen: the header’s findings list through data events (entry 702)', () => {
  it('stays open while data goes stale, a read lands, a device drops and SOL is told', async () => {
    findings = [ON_SERVO1]
    sessions = [SERVO1_SESSION]
    await benchWithServo1()
    fireEvent.click(await screen.findByRole('button', { name: BENCH_COPY.findings.chip(1) }))
    expect(listOpen()).toBe(true)

    // Servo 1's data arrives, then goes stale.
    const auth = useAuthStore.getState()
    const scope = [
      PROJECT,
      `${auth.status}:${auth.user?.email ?? ''}`,
      workspaceSessionGeneration()
    ]
    const device = (at: number): BenchDeviceRecent => ({
      device_id: 'usb/servo1',
      resolved_entity_id: null,
      signals: [
        { signal: 'servo1.load', points: [{ timestamp: new Date(at).toISOString(), value: 1 }] }
      ]
    })
    act(() => {
      stream.set([device(Date.now())])
      benchSampleRing.ingest(JSON.stringify(scope), [device(Date.now())], Date.now())
    })
    await waitFor(() => expect(statusChip()).toBe(BENCH_COPY.status.live(1)))
    expect(listOpen()).toBe(true)
    await pass(10_000)
    await waitFor(() => expect(statusChip()).toBe(BENCH_COPY.status.off))
    expect(listOpen()).toBe(true)

    // A findings read lands with the same findings.
    const reads = pageMock.mock.calls.length
    await bumpLive(findingsLiveKey(PROJECT))
    await waitFor(() => expect(pageMock.mock.calls.length).toBeGreaterThan(reads))
    await pass(1000)
    expect(listOpen()).toBe(true)

    // The realtime source drops the device.
    act(() => stream.set([]))
    await pass(5000)
    expect(listOpen()).toBe(true)

    // A new finding is told to SOL in the open sidebar.
    findings = [ON_SERVO1, { ...LATER, subjects: [SERVO1] }]
    await bumpLive(findingsLiveKey(PROJECT))
    await waitFor(() => expect(told()).toContainEqual(['finding', LATER.id]))
    await pass(1000)
    expect(listOpen()).toBe(true)
  })
})
