// SOLUSDEV-330 P5B-08 (spec 1.5, decision 32): the shell mounts the camera host once, outside the
// screen switch, so a camera kept off the Live Bench page runs whatever page is shown; the rail's
// Live Bench item carries its badge and words while a kept camera is on and the bench does not
// show it; sign-out clears the host. The bench screen is a stub that never feeds; the stream hook
// is a stand-in that counts its mounts; the session list read answers "recording".
import { act, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as ext from '../../lib/api/resources.extensions'
import { useAuthStore } from '../../store/authStore'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { BENCH_COPY } from '../bench/benchCopy.constants'
import type { BenchPart, PartView } from '../bench/benchScreen.types'
import { useCameraHostStore } from '../bench/media/cameraHostStore'
import { useCameraStreamStore } from '../bench/media/cameraStreamStore'
import type { CameraStreamInput, CameraStreamState } from '../bench/media/useCameraStream'
import { workspaceSessionGeneration } from '../graph/workspaceSession'
import { useShellStore } from './shellStore'
import * as switcherHook from './useProjectSwitcher'
import { WorkspaceShell } from './WorkspaceShell'

vi.mock('../bench/BenchScreen', () => ({ BenchScreen: () => <div>bench stub</div> }))
vi.mock('./useProjectSwitcher', () => ({ useProjectSwitcher: vi.fn() }))
vi.mock('../live/useAccountEvents', () => ({ useAccountEvents: vi.fn() }))
vi.mock('../hardware/useDeviceStream', () => ({ useDeviceStream: vi.fn() }))
vi.mock('./useLiveProject', () => ({ useLiveProject: vi.fn() }))
vi.mock('../../lib/api/resources.extensions', async (importOriginal) => ({
  ...(await importOriginal<typeof ext>()),
  listExtensions: vi.fn(),
  listProjectExtensions: vi.fn(),
  listExtensionPins: vi.fn(async () => [])
}))
vi.mock('../../lib/api/resources', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/resources')>()),
  listBenchSessions: vi.fn(async () => [
    {
      id: '00000000-0000-4000-8000-000000000301',
      provider: 'local_media',
      status: 'active',
      mine: true,
      recording: { run_id: 'r1', started_at: '2026-11-22T10:00:00Z' }
    }
  ])
}))

const mounts = vi.hoisted(() => ({ mounted: [] as string[], unmounted: [] as string[] }))
vi.mock('../bench/media/useCameraStream', async (importOriginal) => {
  const { useEffect } = await import('react')
  return {
    ...(await importOriginal<typeof import('../bench/media/useCameraStream')>()),
    useCameraStream: (input: CameraStreamInput): CameraStreamState => {
      const partId = input.part.entity_id
      useEffect(() => {
        mounts.mounted.push(partId)
        return () => void mounts.unmounted.push(partId)
      }, [partId])
      return {
        stream: null,
        phase: 'live',
        link: 'open',
        fps: null,
        width: null,
        height: null,
        behindMs: null,
        lastFrameAt: null,
        recording: true,
        encoderFailed: false
      }
    }
  }
})

const SESSION = '00000000-0000-4000-8000-000000000301'
const CAM_A = '00000000-0000-4000-8000-0000000000e1'
const CAM_B = '00000000-0000-4000-8000-0000000000e2'

const wschPart = (id: string): BenchPart => ({
  partId: id,
  itemId: id,
  addedAt: 1,
  kind: 'camera',
  view: { entity_id: id, name: `cam ${id.slice(-2)}`, channels: [] } as unknown as PartView
})

/** Cameras kept off the page, as the bench left them. */
function wschKeep(ids: readonly string[]): void {
  useCameraHostStore.setState({
    feed: {
      generation: workspaceSessionGeneration(),
      projectId: 'p1',
      email: 'dev@example.dev',
      parts: ids.map(wschPart),
      cameraSessions: new Map(ids.map((id) => [id, SESSION])),
      sessionsRead: true,
      recordingSessions: new Set([SESSION]),
      benchRecording: false
    },
    onPage: false,
    kept: new Map(ids.map((id) => [id, SESSION]))
  })
}

const wschRender = (): ReturnType<typeof render> =>
  render(
    <MemoryRouter>
      <WorkspaceShell />
    </MemoryRouter>
  )

const railBench = (): HTMLElement => document.getElementById('rail-bench') as HTMLElement
const wschBadge = (): Element | null => railBench().querySelector('span[style*="--err"]')

beforeEach(() => {
  mounts.mounted.length = 0
  mounts.unmounted.length = 0
  useShellStore.getState().reset()
  useWorkspaceStore.getState().reset()
  useAuthStore.setState({
    status: 'authenticated',
    user: { email: 'dev@example.dev' },
    onboarded: true
  })
  useWorkspaceStore.setState({ project: { id: 'p1', name: 'Rover MK3' }, linked: true })
  useCameraStreamStore.setState({ entries: {} })
  useCameraHostStore.getState().reset()
  const empty = { data: [], meta: { has_next: false, next_cursor: null } }
  vi.mocked(ext.listExtensions).mockResolvedValue(empty)
  vi.mocked(ext.listProjectExtensions).mockResolvedValue(empty)
  vi.mocked(switcherHook.useProjectSwitcher).mockReturnValue({
    status: 'ready',
    groups: []
  } as unknown as ReturnType<typeof switcherHook.useProjectSwitcher>)
})

describe('WorkspaceShell: the camera host and the rail (decision 32)', () => {
  it('a kept camera runs on every page; the Live Bench item says it is on, also before the bench fed', async () => {
    wschKeep([CAM_A])
    wschRender()
    expect(railBench()).toHaveAttribute('title', BENCH_COPY.camera.onAway(1))
    expect(wschBadge()).not.toBeNull()
    await userEvent.click(screen.getByText('Workspace'))
    await userEvent.click(screen.getByText('Live Bench'))
    expect(await screen.findByText('bench stub')).toBeInTheDocument()
    expect(railBench()).toHaveAttribute('title', BENCH_COPY.camera.onAway(1))
    expect(mounts.mounted).toEqual([CAM_A])
    expect(mounts.unmounted).toEqual([])
  })

  it('two kept cameras: the words count them', () => {
    wschKeep([CAM_A, CAM_B])
    wschRender()
    expect(railBench()).toHaveAttribute('title', BENCH_COPY.camera.onAway(2))
  })

  it('no badge while the bench shows its cameras, nor with nothing kept', () => {
    wschKeep([CAM_A])
    act(() => useCameraHostStore.setState({ onPage: true, kept: new Map() }))
    wschRender()
    expect(railBench()).toHaveAttribute('title', 'Live Bench')
    expect(wschBadge()).toBeNull()
  })

  it('sign-out clears the host and stops the camera', async () => {
    wschKeep([CAM_A])
    wschRender()
    await userEvent.click(screen.getByRole('button', { name: 'Sign out' }))
    expect(useCameraHostStore.getState().feed).toBeNull()
    expect(useCameraHostStore.getState().kept.size).toBe(0)
    expect(mounts.unmounted).toEqual([CAM_A])
  })
})
