// SOLUSDEV-330 P2 — the widgets view (docs/wireflows/workspace.md §Widgets): the widget canvas as
// a detail route of its own, opened from the Live Bench card. A header with Back and the title,
// the canvas host below it, embedded, fed the project, the shared focus and the active sessions.
// The canvas itself is mocked: its own tests and BenchCanvasHost.test.tsx cover it.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import type { WidgetCanvasProps } from '../../canvas'
import { api } from '../../../lib/api/client'
import type { BenchSession, Entity } from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { useFocusStore } from '../focusStore'
import { WorkspaceWidgetsView } from './WorkspaceWidgetsView'

vi.mock('../../canvas', () => ({
  WidgetCanvas: (props: WidgetCanvasProps) => (
    <div
      data-testid="canvas-mock"
      data-project={props.projectId}
      data-focus={props.focus?.entity.entityId ?? 'none'}
    >
      {props.header}
    </div>
  )
}))

vi.mock('../../project/useProjectSources', () => ({
  useProjectSources: () => ({ status: 'loading', sources: [], actions: {} })
}))

vi.mock('../../../lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../lib/api/client')>()),
  api: { request: vi.fn(), requestPage: vi.fn() }
}))

const E1: Entity = {
  id: 'e1',
  type: 'part',
  domain: 'mechanical',
  name: 'elbow motor',
  source_key: 'onshape:e1'
}

const SESSION = { id: 's1', status: 'active', device_ids: ['arm'] } as unknown as BenchSession

const SESSIONS_PATH = '/projects/p1/bench/sessions'

function sessionCalls(): number {
  return vi.mocked(api.request).mock.calls.filter(([path]) => path === SESSIONS_PATH).length
}

function seedProject(): void {
  useWorkspaceStore.setState({ linked: true, project: { id: 'p1', name: 'Rover MK2' } })
}

/** Lets the mocked session read resolve and its state land. */
async function settle(ms = 0): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.clearAllMocks()
  useWorkspaceStore.getState().reset()
  useFocusStore.getState().reset()
  useAuthStore.setState({ status: 'authenticated', user: { email: 'dev@example.dev' } })
  vi.mocked(api.request).mockResolvedValue([] as never)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('WorkspaceWidgetsView', () => {
  it('draws a header with Back and the title Widgets; Back calls onBack', async () => {
    seedProject()
    const onBack = vi.fn()
    render(<WorkspaceWidgetsView onBack={onBack} />)
    await settle()
    expect(screen.getByText('Widgets')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    expect(onBack).toHaveBeenCalledOnce()
  })

  it('mounts the canvas host for the project with the shared focus', async () => {
    seedProject()
    useFocusStore.setState({
      focusedEntityId: 'e1',
      status: 'ready',
      cache: { 'p1:e1@1': { entities: [E1], edges: [], truncated: false } }
    })
    render(<WorkspaceWidgetsView onBack={vi.fn()} />)
    await settle()
    const canvas = screen.getByTestId('canvas-mock')
    expect(canvas).toHaveAttribute('data-project', 'p1')
    expect(canvas).toHaveAttribute('data-focus', 'e1')
    expect(screen.getByText('FOCUSED')).toBeInTheDocument()
    expect(screen.getByText('elbow motor')).toBeInTheDocument()
  })

  it('embedded: neither the title Live Bench nor an Add hardware button', async () => {
    seedProject()
    render(<WorkspaceWidgetsView onBack={vi.fn()} />)
    await settle()
    // The session list said nothing streams: the header says so, and still offers no Add hardware.
    expect(screen.getByText('NOTHING STREAMING')).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Live Bench' })).toBeNull()
    expect(screen.queryByText('Live Bench')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Add hardware' })).toBeNull()
  })

  it('hands the host the active sessions, polled only while the view is mounted', async () => {
    seedProject()
    vi.mocked(api.request).mockResolvedValue([SESSION] as never)
    const view = render(<WorkspaceWidgetsView onBack={vi.fn()} />)
    await settle()
    expect(screen.getByText('AWAITING DEVICE DATA')).toBeInTheDocument()
    expect(sessionCalls()).toBe(1)
    await settle(5_000)
    expect(sessionCalls()).toBe(2)
    view.unmount()
    await settle(20_000)
    expect(sessionCalls()).toBe(2)
  })

  it('with no project: one line and Back, no canvas, no API call', () => {
    const onBack = vi.fn()
    render(<WorkspaceWidgetsView onBack={onBack} />)
    expect(screen.getByText('Open a project to see its widgets.')).toBeInTheDocument()
    expect(screen.queryByTestId('canvas-mock')).toBeNull()
    expect(api.request).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    expect(onBack).toHaveBeenCalledOnce()
  })
})
