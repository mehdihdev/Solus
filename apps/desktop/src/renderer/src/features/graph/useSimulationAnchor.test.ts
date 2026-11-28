// The Workspace's side of the Simulation anchor (SOLUSDEV-330 P9, spec 1.12): the anchor is in
// the drawn graph, never in the ids the layout PUT may save; a pending one-shot selects it on
// mount; the panel's props come from what the Workspace already holds.
import { act, renderHook, waitFor } from '@testing-library/react'
import { useMemo } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Entity, SolusEntry } from '../../lib/api/resources'
import * as workspace from '../../lib/api/workspace'
import { useAuthStore } from '../../store/authStore'
import { resetLiveRevisions } from '../../store/liveRevisionStore'
import {
  requestSimulationNode,
  simulationAnchorId,
  takeSimulationNodeRequest,
  withSimulationAnchor
} from './simulationAnchor'
import { emptySections } from './useSolusConfig'
import { simulationPanel, useSimulationAnchor } from './useSimulationAnchor'
import { useWorkspaceLayout } from './useWorkspaceLayout'

vi.mock('../../lib/api/workspace', () => ({
  getWorkspaceLayout: vi.fn(),
  saveWorkspaceLayout: vi.fn()
}))

const part: Entity = {
  id: 'e1',
  type: 'part',
  domain: 'mechanical',
  name: 'elbow motor',
  source_key: 'onshape:e1'
}
const ANCHOR = simulationAnchorId('p1')

beforeEach(() => {
  vi.clearAllMocks()
  takeSimulationNodeRequest()
  resetLiveRevisions()
  useAuthStore.setState({ accessToken: null, user: null, status: 'unauthenticated' })
  vi.mocked(workspace.getWorkspaceLayout).mockResolvedValue({ version: 0, positions: {} })
  vi.mocked(workspace.saveWorkspaceLayout).mockImplementation(async (_project, body) => ({
    ...body,
    version: body.version + 1
  }))
})

/** The Workspace's wiring: the drawn graph is anchored, the layout's live ids are the snapshot's. */
interface WorkspaceLike {
  merged: ReturnType<typeof withSimulationAnchor>
  liveEntityIds: string[]
  layout: ReturnType<typeof useWorkspaceLayout>
}

function useWorkspaceLike(entities: Entity[]): WorkspaceLike {
  const merged = useMemo(() => withSimulationAnchor({ entities, relations: [] }, 'p1'), [entities])
  const liveEntityIds = useMemo(() => entities.map((entity) => entity.id), [entities])
  const layout = useWorkspaceLayout('p1', true, liveEntityIds)
  return { merged, liveEntityIds, layout }
}

describe('the anchor in the Workspace graph', () => {
  it('is drawn, never a live id, and never saved by the layout PUT', async () => {
    const entities = [part]
    const { result } = renderHook(() => useWorkspaceLike(entities))
    expect(result.current.merged.entities.map((entity) => entity.id)).toEqual(['e1', ANCHOR])
    expect(result.current.liveEntityIds).toEqual(['e1'])
    await waitFor(() => expect(result.current.layout.status).toBe('ready'))
    act(() => result.current.layout.move(ANCHOR, { x: 5, y: 5 }))
    await act(async () => {})
    expect(workspace.saveWorkspaceLayout).not.toHaveBeenCalled()
    act(() => result.current.layout.move('e1', { x: 10, y: 20 }))
    await waitFor(() => expect(workspace.saveWorkspaceLayout).toHaveBeenCalledTimes(1))
    const [, body] = vi.mocked(workspace.saveWorkspaceLayout).mock.calls[0]
    expect(Object.keys(body.positions)).toEqual(['e1'])
  })
})

describe('useSimulationAnchor — the one-shot select', () => {
  it('selects the anchor on mount when a request is pending, once', () => {
    requestSimulationNode()
    const select = vi.fn()
    const { rerender } = renderHook(() => useSimulationAnchor('p1', select))
    expect(select).toHaveBeenCalledExactlyOnceWith(ANCHOR)
    rerender()
    expect(select).toHaveBeenCalledTimes(1)
    expect(takeSimulationNodeRequest()).toBe(false)
  })

  it('selects nothing without a request', () => {
    const select = vi.fn()
    renderHook(() => useSimulationAnchor('p1', select))
    expect(select).not.toHaveBeenCalled()
  })

  it('keeps the request for a later mount while no project is open', () => {
    requestSimulationNode()
    const select = vi.fn()
    renderHook(() => useSimulationAnchor(null, select))
    expect(select).not.toHaveBeenCalled()
    expect(takeSimulationNodeRequest()).toBe(true)
  })
})

describe('simulationPanel — the panel props', () => {
  const test: SolusEntry = {
    id: 't1',
    section: 'tests',
    subsection: null,
    kind: 'sol',
    author: 'sol',
    text: 'elbow sweep',
    name: null,
    artifact_id: null,
    entity_id: 'note-t1',
    media_type: null,
    size_bytes: null,
    created_by: null,
    created_at: '',
    updated_at: ''
  }
  const nodes = {
    state: { status: 'ready' as const, sections: { ...emptySections(), tests: [test] } }
  }
  const ready = { status: 'ready' as const, entities: [part] }

  it('carries the project, the .solus tests, the scoped snapshot and the bench opener', () => {
    const onOpenBench = vi.fn()
    const panel = simulationPanel('p1', nodes, { entities: [part] }, ready, { onOpenBench })
    expect(panel).toEqual({
      projectId: 'p1',
      tests: [test],
      testsStatus: 'ready',
      entities: [part],
      namesStatus: 'ready',
      onOpenBench
    })
  })

  it.each(['loading', 'offline'] as const)('carries a .solus that is %s as such', (status) => {
    const reading = { state: { ...nodes.state, status } }
    expect(simulationPanel('p1', reading, { entities: [] }, ready, {})?.testsStatus).toBe(status)
  })

  it.each([
    ['loading', { status: 'loading', entities: null }],
    ['unread', { status: 'ready', entities: null }],
    ['unread', { status: 'offline', entities: null }],
    ['unread', { status: 'error', entities: null }],
    ['ready', { status: 'ready', entities: [] }]
  ] as const)('reads part names as %s from the snapshot %o', (namesStatus, snapshot) => {
    const panel = simulationPanel('p1', nodes, { entities: [] }, snapshot, {})
    expect(panel?.namesStatus).toBe(namesStatus)
  })

  it('is absent without a project', () => {
    expect(simulationPanel(null, nodes, { entities: [part] }, ready, {})).toBeUndefined()
  })
})
