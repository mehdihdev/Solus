// SOLUSDEV-330 P6-22: a recording opened from a file, on the screen (live-bench.md §7, §11,
// §11a). The file input lives outside the add menu (the menu closes on Open), a picked file
// uploads with the sessions bar's pending chip, and a done job opens the session view.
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

const RUN = {
  id: RUN_ID,
  robot_id: null,
  session_id: null,
  name: 'arm.db3',
  origin: 'recorded',
  subject: { kind: 'recording', root_id: null, part_ids: [], source: 'recording' },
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
const job = (state: ImportJob['state']): ImportJob => ({
  importId: IMPORT,
  state,
  name: 'arm.db3',
  format: 'ros2_db3',
  bytes: 2048,
  runId: null,
  reason: null,
  limit: null,
  createdAt: '2026-11-22T10:00:00Z',
  updatedAt: '2026-11-22T10:00:00Z'
})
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

let runsListed: unknown[]

function answer(called: string): unknown {
  if (called.includes('/bench/part-views')) return { parts: [], complete: true }
  if (called.endsWith('/bench/sessions')) return []
  if (called.includes('/bench/runs?')) return { runs: runsListed, next_cursor: null }
  if (called.endsWith(`/bench/runs/${RUN_ID}`)) return DETAIL
  if (called.endsWith(`/bench/recordings/${IMPORT}`)) return DONE_JOB
  if (called.includes('/bench/telemetry-devices')) return { device_ids: [] }
  if (called.includes('/bench/device-recent')) return { devices: [] }
  return []
}

const listReads = (): number =>
  requestMock.mock.calls.filter(([called]) => called.includes('/bench/runs?')).length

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
  runsListed = []
  requestMock.mockImplementation(async (called: string) => answer(called) as never)
  pageMock.mockImplementation(
    async () => ({ data: [], meta: { has_next: false, next_cursor: null } }) as never
  )
})

describe('BenchScreen: a recording opened from a file', () => {
  it('has a hidden file input outside the menu that the file row’s Open clicks', async () => {
    const { container } = render(<BenchScreen />)
    const input = fileInput(container)
    expect(input).toHaveAttribute('accept', '.mcap,.db3')
    expect(input.hidden).toBe(true)
    const click = vi.spyOn(input, 'click')
    fireEvent.click(await screen.findByRole('button', { name: BENCH_COPY.empty.title }))
    const menu = await screen.findByRole('dialog', { name: BENCH_COPY.menu.title })
    expect(menu.contains(input)).toBe(false)
    const { menuRow } = BENCH_COPY.recording
    fireEvent.click(within(menu).getByRole('button', { name: `${menuRow.open} ${menuRow.title}` }))
    expect(click).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(fileInput(container)).toBe(input)
  })

  it('uploads a picked file with the pending chip, then opens the session view when done', async () => {
    let accept: (value: ImportJob) => void = () => undefined
    uploadMock.mockImplementation((_project, _file, onProgress) => {
      onProgress(512, 2048)
      return new Promise<ImportJob>((resolve) => {
        accept = resolve
      })
    })
    const { container } = render(<BenchScreen />)
    const bar = screen.getByRole('navigation', { name: 'Sessions' })
    await waitFor(() => expect(listReads()).toBe(1))
    const file = new File([new Uint8Array(2048)], 'arm.db3')
    fireEvent.change(fileInput(container), { target: { files: [file] } })

    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(1))
    expect(uploadMock.mock.calls[0][0]).toBe(PROJECT)
    expect(uploadMock.mock.calls[0][1]).toBe(file)
    expect(await within(bar).findByText('arm.db3 · uploading 25%')).toBeInTheDocument()

    runsListed = [RUN]
    accept(job('queued'))
    expect(await within(bar).findByText('arm.db3 · reading topics')).toBeInTheDocument()
    expect(
      await screen.findByRole('region', { name: 'arm.db3' }, { timeout: 3000 })
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: BENCH_COPY.sessions.backToLive })).toBeInTheDocument()
    expect(within(bar).queryByText(/reading topics|checking|uploading/)).toBeNull()
    // The bar is read again: its first read had no run, now the imported chip is there.
    expect(await within(bar).findByRole('button', { name: /^arm\.db3 · recorded/ })).toBeVisible()
  })

  it('says a file the desktop refuses in the header slot, with no upload', async () => {
    const { container } = render(<BenchScreen />)
    await waitFor(() => expect(listReads()).toBe(1))
    fireEvent.change(fileInput(container), { target: { files: [new File([], 'arm.db3')] } })
    expect(await screen.findByText(BENCH_COPY.recording.refused.empty)).toBeInTheDocument()
    expect(uploadMock).not.toHaveBeenCalled()
  })
})
