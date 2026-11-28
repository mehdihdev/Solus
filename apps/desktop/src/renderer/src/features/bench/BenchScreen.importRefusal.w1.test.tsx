// SOLUSDEV-330 W1 ruling 4: an upload refusal is seen wherever the person is. A second file picked
// while the first is still read is refused by the server; the first import then opens its run,
// and the session view's header draws the refusal in its message slot until the person's next act.
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../lib/api/client'
import { ApiError } from '../../lib/api/envelope.types'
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
import { uploadRecording, type ImportJob } from './recordings/recordingApi'
import { useOpenedSessionFindings } from './sessions/openedSessionFindings'

vi.mock('../../lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/client')>()),
  api: { request: vi.fn(), requestPage: vi.fn() }
}))
vi.mock('./recordings/recordingApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./recordings/recordingApi')>()),
  uploadRecording: vi.fn()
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
const uploadMock = vi.mocked(uploadRecording)
const PROJECT = 'p1'
const IMPORT = '0b8f3c1e-2d4a-4e5f-9a6b-7c8d9e0f1a2b'
const RUN_ID = '00000000-0000-4000-8000-000000000200'
const STARTED = '2026-11-22T09:00:00Z'
const IN_FLIGHT = 'One recording is already being opened.'

const RUN = {
  id: RUN_ID,
  robot_id: null,
  session_id: null,
  name: 'arm.db3',
  origin: 'recorded',
  status: 'completed',
  started_at: STARTED,
  ended_at: '2026-11-22T09:00:12Z',
  packet_count: 0,
  drop_count: 0,
  artifact_id: null
}
const DETAIL = {
  summary: RUN,
  manifest: {
    schema_version: 1,
    robot_id: null,
    started_at: STARTED,
    packets: [],
    sensors: [],
    parts: [],
    snapshots: [],
    findings: []
  }
}
const QUEUED: ImportJob = {
  importId: IMPORT,
  state: 'queued',
  name: 'arm.db3',
  format: 'ros2_db3',
  bytes: 2048,
  runId: null,
  reason: null,
  limit: null,
  createdAt: '2026-11-22T10:00:00Z',
  updatedAt: '2026-11-22T10:00:00Z'
}
const DONE_JOB = {
  import_id: IMPORT,
  state: 'done',
  name: 'arm.db3',
  format: 'ros2_db3',
  bytes: 2048,
  run_id: RUN_ID,
  reason: null,
  limit: null,
  created_at: '2026-11-22T10:00:00Z',
  updated_at: '2026-11-22T10:00:05Z'
}

/** The job read waits here until the test lets the first import finish. */
let finishJob: () => void = () => undefined
let jobHeld: Promise<void>

function answer(called: string): unknown {
  if (called.includes('/bench/part-views')) return { parts: [], complete: true }
  if (called.endsWith('/bench/sessions')) return []
  if (called.includes('/bench/runs?')) return { runs: [], next_cursor: null }
  if (called.endsWith(`/bench/runs/${RUN_ID}`)) return DETAIL
  if (called.includes('/bench/telemetry-devices')) return { device_ids: [] }
  if (called.includes('/bench/device-recent')) return { devices: [] }
  return []
}

const fileInput = (container: HTMLElement): HTMLInputElement => {
  const input = container.querySelector<HTMLInputElement>('input[type="file"][accept=".mcap,.db3"]')
  if (!input) throw new Error('no recording file input')
  return input
}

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
  jobHeld = new Promise<void>((resolve) => {
    finishJob = resolve
  })
  requestMock.mockImplementation(async (called: string) => {
    if (called.endsWith(`/bench/recordings/${IMPORT}`)) {
      await jobHeld
      return DONE_JOB as never
    }
    return answer(called) as never
  })
  pageMock.mockImplementation(
    async () => ({ data: [], meta: { has_next: false, next_cursor: null } }) as never
  )
})

describe('BenchScreen: an upload refusal after the view changed', () => {
  it('shows the second pick’s refusal in the session view the first import opened', async () => {
    uploadMock
      .mockResolvedValueOnce(QUEUED)
      .mockRejectedValueOnce(new ApiError(409, 'import_in_flight', IN_FLIGHT))
    const { container } = render(<BenchScreen />)
    const bar = screen.getByRole('navigation', { name: 'Sessions' })
    fireEvent.change(fileInput(container), {
      target: { files: [new File([new Uint8Array(2048)], 'arm.db3')] }
    })
    expect(await screen.findByText('arm.db3 · reading topics', undefined, { timeout: 3000 }))
    fireEvent.change(fileInput(container), {
      target: { files: [new File([new Uint8Array(2048)], 'leg.db3')] }
    })
    expect((await screen.findByRole('alert')).textContent).toBe(IN_FLIGHT)

    finishJob()
    expect(
      await screen.findByRole('region', { name: 'arm.db3' }, { timeout: 3000 })
    ).toBeInTheDocument()
    const back = screen.getByRole('button', { name: BENCH_COPY.sessions.backToLive })
    expect(screen.getByRole('alert').textContent).toBe(IN_FLIGHT)
    expect(bar).toBeInTheDocument()

    // "Back to live" is the person's next act: it clears the refusal, as every act does.
    fireEvent.click(back)
    await waitFor(() => expect(screen.queryByText(IN_FLIGHT)).toBeNull())
  })
})
