// SOLUSDEV-330 P2-21: the session-file import of "All sessions" (live-bench.md §11). The import
// cases of the old Runs section, re-homed: the robot search, the local file, the recorded origin.
// The form posts through `importRun`, says the server's refusal as text, and offers the
// "Synthetic fixture" origin in a dev build only.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { listEntities, uploadArtifact } from '../../../lib/api/resources'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { BENCH_COPY } from '../benchCopy.constants'
import { importRun, type RunSummary } from '../runs/runsApi'
import { SessionImportForm } from './SessionImportForm'

vi.mock('../runs/runsApi', () => ({ importRun: vi.fn() }))
vi.mock('../../../lib/api/resources', () => ({
  listEntities: vi.fn(),
  uploadArtifact: vi.fn(),
  ARTIFACT_MAX_BYTES: 8388608
}))

type Robots = Awaited<ReturnType<typeof listEntities>>
type Uploaded = Awaited<ReturnType<typeof uploadArtifact>>

const FILE_LABEL = 'Import a Solus session file (.json)'
const robot = (id: string, name: string, extra: Record<string, unknown> = {}): Robots[number] =>
  ({
    id,
    name,
    type: 'physical_robot',
    origin: 'manual',
    source_id: null,
    project_id: 'p',
    ...extra
  }) as Robots[number]

const UPLOADED: Uploaded = {
  artifact_id: 'a',
  uri: '',
  media_type: 'application/json',
  storage: 'local',
  size_bytes: 2,
  summary: null
}
const IMPORTED: RunSummary = {
  id: 'run',
  robot_id: 'robot',
  session_id: null,
  name: 'Recorded',
  origin: 'recorded',
  status: 'completed',
  started_at: '2026-01-01T00:00:00Z',
  ended_at: '2026-01-01T00:01:00Z',
  packet_count: 3,
  drop_count: 0,
  artifact_id: 'a'
}

const jsonFile = (name = 'run.json'): File => new File(['{}'], name, { type: 'application/json' })

/** Choose the saved robot, name the session and pick a file: everything the import needs. */
async function fill(file: File = jsonFile(), name = 'Recorded'): Promise<void> {
  await within(screen.getByLabelText('Run robot')).findByRole('option', { name: 'Follower' })
  fireEvent.change(screen.getByLabelText('Run robot'), { target: { value: 'robot' } })
  fireEvent.change(screen.getByLabelText('Run name'), { target: { value: name } })
  fireEvent.change(screen.getByLabelText(FILE_LABEL), { target: { files: [file] } })
}

const importButton = (): HTMLElement => screen.getByRole('button', { name: 'Import recording' })

beforeEach(() => {
  vi.clearAllMocks()
  useWorkspaceStore.getState().reset()
  vi.mocked(listEntities).mockResolvedValue([robot('robot', 'Follower')])
  vi.mocked(uploadArtifact).mockResolvedValue(UPLOADED)
  vi.mocked(importRun).mockResolvedValue(IMPORTED)
})

afterEach(() => {
  vi.unstubAllEnvs()
})

describe('SessionImportForm: the fields', () => {
  it('labels the file field as a Solus session file', async () => {
    render(<SessionImportForm projectId="p" />)
    const field = screen.getByLabelText(FILE_LABEL)
    expect(field).toHaveAttribute('type', 'file')
    expect(field).toHaveAttribute('accept', '.json,application/json')
    await within(screen.getByLabelText('Run robot')).findByRole('option', { name: 'Follower' })
  })

  it('searches saved robots and lists only this project’s own, hand-made ones', async () => {
    vi.mocked(listEntities).mockResolvedValue([
      robot('robot', 'Follower'),
      robot('synced', 'Synced arm', { source_id: 'src' }),
      robot('foreign', 'Other project', { project_id: 'q' }),
      robot('part', 'A part', { type: 'part' })
    ])
    render(<SessionImportForm projectId="p" />)
    const select = screen.getByLabelText('Run robot')
    await within(select).findByRole('option', { name: 'Follower' })
    expect(within(select).queryByRole('option', { name: 'Synced arm' })).toBeNull()
    expect(within(select).queryByRole('option', { name: 'Other project' })).toBeNull()
    expect(within(select).queryByRole('option', { name: 'A part' })).toBeNull()

    fireEvent.change(screen.getByLabelText('Find run robot'), { target: { value: 'foll' } })
    await waitFor(() =>
      expect(listEntities).toHaveBeenLastCalledWith('p', {
        type: 'physical_robot',
        q: 'foll',
        limit: 24
      })
    )
  })

  it('says so when the saved robots cannot be read', async () => {
    vi.mocked(listEntities).mockRejectedValue(new Error('offline'))
    render(<SessionImportForm projectId="p" />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Saved robots could not be loaded.')
  })
})

describe('SessionImportForm: the import', () => {
  it('uploads the file, posts through importRun as recorded and reports the run', async () => {
    const onImported = vi.fn()
    render(<SessionImportForm projectId="p" onImported={onImported} />)
    expect(importButton()).toBeDisabled()
    const file = jsonFile()
    await fill(file, '  Recorded  ')
    fireEvent.click(importButton())
    await waitFor(() => expect(onImported).toHaveBeenCalledExactlyOnceWith(IMPORTED))
    expect(uploadArtifact).toHaveBeenCalledExactlyOnceWith('p', file)
    expect(importRun).toHaveBeenCalledExactlyOnceWith('p', {
      robot_id: 'robot',
      artifact_id: 'a',
      name: 'Recorded',
      origin: 'recorded'
    })
    expect(screen.queryByRole('alert')).toBeNull()
  })
})

describe('SessionImportForm: after an import', () => {
  it('says what was imported and empties the name and the file, so it is not imported twice', async () => {
    const onImported = vi.fn()
    vi.mocked(importRun).mockResolvedValue({ ...IMPORTED, name: '<b>Recorded</b>' })
    const { container } = render(<SessionImportForm projectId="p" onImported={onImported} />)
    await fill()
    fireEvent.click(importButton())

    const said = await screen.findByText(BENCH_COPY.sessions.imported('<b>Recorded</b>'))
    expect(said).toHaveAttribute('role', 'status')
    expect(container.querySelector('b')).toBeNull()
    expect(screen.getByLabelText('Run name')).toHaveValue('')
    expect((screen.getByLabelText(FILE_LABEL) as HTMLInputElement).files).toHaveLength(0)
    expect(importButton()).toBeDisabled()
    fireEvent.click(importButton())
    expect(importRun).toHaveBeenCalledTimes(1)
    expect(onImported).toHaveBeenCalledTimes(1)
  })

  it('stops saying what was imported once the next import starts', async () => {
    render(<SessionImportForm projectId="p" />)
    await fill()
    fireEvent.click(importButton())
    await screen.findByText(BENCH_COPY.sessions.imported('Recorded'))

    vi.mocked(importRun).mockRejectedValue(new Error('The manifest names no robot.'))
    await fill(jsonFile('next.json'), 'Next')
    fireEvent.click(importButton())
    expect(await screen.findByRole('alert')).toHaveTextContent('The manifest names no robot.')
    expect(screen.queryByText(BENCH_COPY.sessions.imported('Recorded'))).toBeNull()
    // A refused import keeps what was filled in.
    expect(screen.getByLabelText('Run name')).toHaveValue('Next')
  })
})

describe('SessionImportForm: an import that does not go through', () => {
  it('reports the server’s refusal as text', async () => {
    const onImported = vi.fn()
    vi.mocked(importRun).mockRejectedValue(new Error('<b>The manifest names no robot.</b>'))
    const { container } = render(<SessionImportForm projectId="p" onImported={onImported} />)
    await fill()
    fireEvent.click(importButton())
    expect(await screen.findByRole('alert')).toHaveTextContent(
      '<b>The manifest names no robot.</b>'
    )
    expect(container.querySelector('b')).toBeNull()
    expect(onImported).not.toHaveBeenCalled()
    // The form can be used again after a refusal.
    expect(importButton()).toBeEnabled()
  })

  it('never imports after the project changes while a local upload is pending', async () => {
    let finish!: (value: Uploaded) => void
    vi.mocked(uploadArtifact).mockReturnValue(
      new Promise((resolve) => {
        finish = resolve
      })
    )
    useWorkspaceStore.setState({ project: { id: 'p', name: 'P' } })
    render(<SessionImportForm projectId="p" />)
    await fill()
    fireEvent.click(importButton())
    await waitFor(() => expect(uploadArtifact).toHaveBeenCalledTimes(1))
    act(() => {
      useWorkspaceStore.setState({ project: { id: 'q', name: 'Q' } })
      useWorkspaceStore.setState({ project: { id: 'p', name: 'P' } })
    })
    await act(async () => {
      finish(UPLOADED)
    })
    expect(importRun).not.toHaveBeenCalled()
  })

  it('rejects an oversized file before uploading', async () => {
    render(<SessionImportForm projectId="p" />)
    const file = jsonFile('large.json')
    Object.defineProperty(file, 'size', { value: 8388609 })
    await fill(file, 'Large')
    fireEvent.click(importButton())
    expect(await screen.findByText(/at most 8 MiB/)).toBeInTheDocument()
    expect(uploadArtifact).not.toHaveBeenCalled()
    expect(importRun).not.toHaveBeenCalled()
  })
})

describe('SessionImportForm: the declared origin', () => {
  it('offers the Synthetic fixture origin in a dev build, and posts it', async () => {
    vi.stubEnv('DEV', true)
    render(<SessionImportForm projectId="p" />)
    const origin = screen.getByLabelText('Recording origin')
    expect(within(origin).getByRole('option', { name: 'Synthetic fixture' })).toBeInTheDocument()
    await fill()
    fireEvent.change(origin, { target: { value: 'synthetic' } })
    fireEvent.click(importButton())
    await waitFor(() => expect(importRun).toHaveBeenCalledTimes(1))
    expect(vi.mocked(importRun).mock.calls[0][1].origin).toBe('synthetic')
  })

  it('offers no Synthetic fixture origin outside a dev build', async () => {
    vi.stubEnv('DEV', false)
    render(<SessionImportForm projectId="p" />)
    expect(screen.queryByRole('option', { name: 'Synthetic fixture' })).toBeNull()
    expect(screen.queryByLabelText('Recording origin')).toBeNull()
    await fill()
    fireEvent.click(importButton())
    await waitFor(() => expect(importRun).toHaveBeenCalledTimes(1))
    expect(vi.mocked(importRun).mock.calls[0][1].origin).toBe('recorded')
  })
})
