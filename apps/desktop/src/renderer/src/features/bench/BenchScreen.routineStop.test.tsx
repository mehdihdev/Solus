// SOLUSDEV-330 (merge of SOLUSDEV-326 P8-T11): the Stop of a running routine shows in the rebuilt
// bench header, for the robots this bench's sessions observe and for no other
// (docs/wireflows/hardware-onboarding.md, "The Live Bench Stop"; live-bench.md §3). The screen's
// reads are mocked at `api.request`; the open card and its status are the Hardware page's own.
import { act, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../lib/api/client'
import { getStepStatus } from '../../lib/api/hardware'
import type { BenchSession } from '../../lib/api/resources'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { fetchOpenCards } from '../hardware/cardsApi'
import { openCard } from '../hardware/testing/cards'
import { useSolSidebarStore } from '../sol/sidebar/solSidebarStore'
import type { SolChat } from '../sol/useSolChat'
import { useShellStore } from '../workspace/shellStore'
import type { BenchRealtimeData } from './BenchRealtime'
import { BenchScreen } from './BenchScreen'
import type { PartView } from './benchScreen.types'
import { benchSampleRing } from './data/benchSampleRing'
import { useBenchFindingFocusStore } from './findings/benchFindingFocusStore'
import { useBenchLayoutStore } from './layout/benchLayoutStore'

vi.mock('../../lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/client')>()),
  api: { request: vi.fn(), requestPage: vi.fn() }
}))
vi.mock('../hardware/cardsApi', () => ({ fetchOpenCards: vi.fn() }))
vi.mock('../../lib/api/hardware', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/hardware')>()),
  getStepStatus: vi.fn()
}))
const routineChat = vi.hoisted(() => ({
  streaming: false,
  sendBenchNotice: vi.fn(async (): Promise<boolean> => true)
}))
vi.mock('../sol/useSolChat', () => ({
  useSolChat: (): SolChat => routineChat as unknown as SolChat
}))
vi.mock('./BenchRealtime', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./BenchRealtime')>()),
  useBenchRealtime: (project: string): BenchRealtimeData => ({
    project,
    ready: true,
    blocked: false,
    clock: 0,
    devices: [],
    receivedAt: 0,
    focused: null,
    events: [],
    eventsFailed: false
  })
}))

const PROJECT = 'p1'
const ARM = '00000000-0000-4000-8000-000000000021'
const ELBOW = '00000000-0000-4000-8000-000000000022'
const SESSIONS_PATH = `/projects/${PROJECT}/bench/sessions`

const ELBOW_VIEW = {
  entity_id: ELBOW,
  name: 'elbow',
  model: null,
  root_id: ARM,
  robot_id: ARM,
  robot_name: 'SO-101',
  robot_in_graph: true,
  in_graph: true,
  plain: false,
  device_keys: ['usb/arm'],
  channels: [
    {
      name: 'elbow.position',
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

const armSession = (extra: Partial<BenchSession> = {}): BenchSession => ({
  id: '00000000-0000-4000-8000-000000000100',
  mode: 'real',
  provider: 'robot',
  status: 'active',
  link: 'streaming',
  label: 'SO-101',
  created_at: '2026-11-23T10:00:00Z',
  ended_at: null,
  device: null,
  device_ids: ['usb/arm'],
  counts: { ingested: 1, unresolved: 0 },
  last_summary: null,
  robot_entity_id: ARM,
  subject: { kind: 'robot', root_id: ARM, name: 'SO-101', part_ids: [] },
  part_ids: [ELBOW],
  links: [],
  mine: true,
  started_via: 'bench',
  recording: null,
  ...extra
})

let routineSessions: BenchSession[]

function routineAnswer(path: string, options: { method?: string } | undefined): unknown {
  if (path.includes('/bench/part-views')) return { parts: [ELBOW_VIEW], complete: true }
  if (path === SESSIONS_PATH) return routineSessions
  if (path.startsWith(SESSIONS_PATH) && options?.method !== 'POST')
    return { session_id: path.split('/').at(-2), parts: [], assessed_at: null, truncated: false }
  if (path.includes('/bench/runs?')) return { runs: [], next_cursor: null }
  if (path.includes('/bench/telemetry-devices')) return { device_ids: [] }
  return []
}

const runningRow = (): void =>
  void vi.mocked(fetchOpenCards).mockResolvedValue({
    card: openCard({ tool: 'hardware.routine_running' }, { kind: 'step', receipt: '' }),
    queued: 0
  })
const movingRobot = (robot_id: string): void =>
  void vi
    .mocked(getStepStatus)
    .mockResolvedValue({ line: 'Moving', ok: false, done: 1, total: 40, robot_id })
const pass = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
const benchHeader = (): HTMLElement => {
  const header = document.querySelector<HTMLElement>('header.bench-header')
  if (!header) throw new Error('the bench has no header')
  return header
}

async function mountBench(): Promise<void> {
  useWorkspaceStore.setState({ linked: true, project: { id: PROJECT, name: 'Rover MK2' } })
  useBenchLayoutStore.getState().addItems([{ id: ELBOW, kind: 'part' }], 'menu')
  render(<BenchScreen />)
  await screen.findByRole('button', { name: '+ Add' })
  await pass(1_500) // the Stop's own read of the open card, then of the running row's status
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.useFakeTimers({ shouldAdvanceTime: true })
  localStorage.clear()
  useWorkspaceStore.getState().reset()
  useShellStore.getState().reset()
  useSolSidebarStore.getState().reset()
  useBenchFindingFocusStore.getState().resetScope()
  benchSampleRing.reset()
  useBenchLayoutStore.getState().open({ email: null, projectId: 'reset' })
  useBenchLayoutStore.getState().open({ email: null, projectId: PROJECT })
  routineSessions = [armSession()]
  vi.mocked(api.request).mockImplementation(
    async (path: string, options?: unknown) =>
      routineAnswer(path, options as { method?: string } | undefined) as never
  )
  vi.mocked(api.requestPage).mockImplementation(
    async () => ({ data: [], meta: { has_next: false, next_cursor: null } }) as never
  )
  vi.mocked(fetchOpenCards).mockResolvedValue({ card: null, queued: 0 })
  movingRobot(ARM)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('BenchScreen: the Stop of a running routine', () => {
  it('shows Stop in the bench header while a routine moves a robot this bench observes', async () => {
    runningRow()
    await mountBench()
    await waitFor(() =>
      expect(within(benchHeader()).getByRole('button', { name: 'Stop' })).toBeInTheDocument()
    )
  })

  it('shows no Stop for a routine that moves another robot', async () => {
    runningRow()
    movingRobot('00000000-0000-4000-8000-000000000099')
    await mountBench()
    expect(within(benchHeader()).queryByRole('button', { name: 'Stop' })).toBeNull()
  })

  it('shows no Stop while no routine runs', async () => {
    await mountBench()
    expect(within(benchHeader()).queryByRole('button', { name: 'Stop' })).toBeNull()
  })

  it('shows no Stop on a bench that observes no robot, whatever card is open', async () => {
    routineSessions = []
    runningRow()
    await mountBench()
    expect(within(benchHeader()).queryByRole('button', { name: 'Stop' })).toBeNull()
  })
})
