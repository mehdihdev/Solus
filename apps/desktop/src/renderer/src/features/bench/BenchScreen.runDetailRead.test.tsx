// SOLUSDEV-330 P4 review D1.4: an opened session reads its run detail once. The header's findings
// chip (V9) takes its count from the session view's own read, not from a read of its own, and the
// polls while SOL writes the write-up add no read for the header.
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../lib/api/client'
import * as resources from '../../lib/api/resources'
import { useWorkspaceStore } from '../../store/workspaceStore'
import * as solApi from '../sol/solApi'
import { resetSolChatSessions } from '../sol/solChatStore'
import { useSolSessionStore } from '../sol/solSessionStore'
import { useSolSidebarStore } from '../sol/sidebar/solSidebarStore'
import { useShellStore } from '../workspace/shellStore'
import { BenchScreen } from './BenchScreen'
import { BENCH_COPY } from './benchCopy.constants'
import { benchSampleRing } from './data/benchSampleRing'
import { useBenchFindingFocusStore } from './findings/benchFindingFocusStore'
import { useBenchLayoutStore } from './layout/benchLayoutStore'
import { useOpenedSessionFindings } from './sessions/openedSessionFindings'

vi.mock('../../lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/client')>()),
  api: { request: vi.fn(), requestPage: vi.fn() }
}))
vi.mock('../sol/solApi', async (importOriginal) => ({
  ...(await importOriginal<typeof solApi>()),
  listSolConfirmations: vi.fn(async () => []),
  listSolTurns: vi.fn(async () => []),
  createSolConversation: vi.fn(),
  streamSolMessage: vi.fn()
}))
vi.mock('../../lib/api/resources', async (importOriginal) => ({
  ...(await importOriginal<typeof resources>()),
  classifyQuery: vi.fn(() => new Promise(() => undefined))
}))
vi.mock('../sol/ProcessStrip', () => ({ ProcessStrip: () => null }))

const requestMock = vi.mocked(api.request)
const pageMock = vi.mocked(api.requestPage)
const PROJECT = 'p1'
const RUN_ID = '00000000-0000-4000-8000-000000000200'
const STARTED = '2026-11-17T10:00:00Z'

const RUN = {
  id: RUN_ID,
  robot_id: null,
  session_id: null,
  name: 'pick and place',
  origin: 'live',
  status: 'completed',
  started_at: STARTED,
  ended_at: '2026-11-17T10:03:00Z',
  packet_count: 0,
  drop_count: 0,
  artifact_id: null
}
const finding = (n: number): Record<string, unknown> => ({
  finding_id: `00000000-0000-4000-8000-00000000030${n}`,
  rule_id: 'stall',
  subjects: ['00000000-0000-4000-8000-000000000014'],
  severity: 'warning',
  count: 1,
  first_seen: STARTED,
  last_seen: STARTED
})
const MANIFEST = {
  schema_version: 1,
  robot_id: null,
  started_at: STARTED,
  packets: [],
  sensors: [],
  parts: [],
  snapshots: [],
  findings: [finding(1), finding(2)]
}
const writeUp = (state: 'writing' | 'written'): Record<string, unknown> => ({
  version: 1,
  state,
  sol_mode: 'expert',
  generated_at: STARTED,
  model_made: false,
  plan_digest: '0'.repeat(64),
  compared_with: null,
  trimmed: false,
  blocks: { what_happened: [], findings: [], comparison: null, what_changed: null, try_next: null }
})

let details: unknown[]

function answer(called: string): unknown {
  if (called.includes('/bench/part-views')) return { parts: [], complete: true }
  if (called.endsWith('/bench/sessions')) return []
  if (called.includes('/bench/runs?')) return { runs: [RUN], next_cursor: null }
  if (called.endsWith(`/bench/runs/${RUN_ID}`))
    return details.length > 1 ? details.shift() : details[0]
  if (called.includes('/bench/telemetry-devices')) return { device_ids: [] }
  if (called.includes('/bench/device-recent')) return { devices: [] }
  return []
}

const detailReads = (): number =>
  requestMock.mock.calls.filter(([called]) => called.endsWith(`/bench/runs/${RUN_ID}`)).length

async function openSession(): Promise<HTMLElement> {
  const { container } = render(<BenchScreen />)
  fireEvent.click(await screen.findByRole('button', { name: BENCH_COPY.empty.title }))
  const menu = await screen.findByRole('dialog', { name: BENCH_COPY.menu.title })
  fireEvent.click(await within(menu).findByRole('button', { name: BENCH_COPY.menu.open }))
  await screen.findByRole('region', { name: 'pick and place' })
  return container
}

const chip = (container: HTMLElement): string | null =>
  container.querySelector('.bench-header .bench-findings-chip__button')?.textContent ?? null

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  useWorkspaceStore.getState().reset()
  useShellStore.getState().reset()
  useSolSidebarStore.getState().reset()
  useBenchFindingFocusStore.getState().resetScope()
  benchSampleRing.reset()
  useOpenedSessionFindings.setState({ counts: new Map() })
  resetSolChatSessions()
  useSolSessionStore.setState({ streaming: false, conversationByProject: {} })
  useBenchLayoutStore.getState().open({ email: null, projectId: 'reset' })
  useBenchLayoutStore.getState().open({ email: null, projectId: PROJECT })
  useWorkspaceStore.setState({ linked: true, project: { id: PROJECT, name: 'Rover MK2' } })
  details = [{ summary: RUN, manifest: MANIFEST, write_up: writeUp('written') }]
  requestMock.mockImplementation(async (called: string) => answer(called) as never)
  pageMock.mockImplementation(
    async () => ({ data: [], meta: { has_next: false, next_cursor: null } }) as never
  )
})

describe('BenchScreen: an opened session reads its detail once', () => {
  it('reads the run detail once and the header chip counts its findings', async () => {
    const container = await openSession()

    await waitFor(() => expect(chip(container)).toBe(BENCH_COPY.findings.chip(2)))
    expect(detailReads()).toBe(1)
  })

  it('adds no read for the header while SOL writes, and keeps the count', async () => {
    details = [
      { summary: RUN, manifest: MANIFEST, write_up: writeUp('writing') },
      { summary: RUN, manifest: MANIFEST, write_up: writeUp('written') }
    ]
    const container = await openSession()
    await waitFor(() => expect(chip(container)).toBe(BENCH_COPY.findings.chip(2)))
    expect(detailReads()).toBe(1)

    await waitFor(() => expect(detailReads()).toBe(2), { timeout: 4000 })
    expect(chip(container)).toBe(BENCH_COPY.findings.chip(2))
  })

  it('draws no run chip once the session is closed, and the count is forgotten', async () => {
    const container = await openSession()
    await waitFor(() => expect(chip(container)).toBe(BENCH_COPY.findings.chip(2)))
    expect(useOpenedSessionFindings.getState().countOf(RUN_ID)).toBe(2)

    fireEvent.click(screen.getByRole('button', { name: BENCH_COPY.sessions.backToLive }))
    await waitFor(() => expect(screen.queryByRole('region', { name: 'pick and place' })).toBeNull())
    expect(container.querySelector('.bench-header__run')).toBeNull()
    // The view forgets its count when it goes: no later view or sign-in reads it.
    expect(useOpenedSessionFindings.getState().countOf(RUN_ID)).toBeUndefined()
  })
})
