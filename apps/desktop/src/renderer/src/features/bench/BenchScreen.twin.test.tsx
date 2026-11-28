// SOLUSDEV-330 P8-15: the Digital twin on the bench screen (live-bench.md §6 "Digital twin", §4):
// the twin read is sent the bench's roots and parts, its window is drawn in the grid and keeps a
// slot (`twin_at`), the picker names a `cad` item by its CAD node and choosing it scrolls to the
// twin, a kept robot's `[Connect]` posts its start, and a viewer that cannot draw says so.
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { useEffect } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../../lib/api/client'
import { useWorkspaceStore } from '../../store/workspaceStore'
import { useShellStore } from '../workspace/shellStore'
import { BenchScreen } from './BenchScreen'
import type { PartView } from './benchScreen.types'
import { benchSampleRing } from './data/benchSampleRing'
import { useBenchFindingFocusStore } from './findings/benchFindingFocusStore'
import { useBenchLayoutStore } from './layout/benchLayoutStore'
import { TWIN_COPY } from './twin/twinCopy.constants'

vi.mock('../../lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../lib/api/client')>()),
  api: { request: vi.fn(), requestPage: vi.fn() }
}))
vi.mock('../sol/ProcessStrip', () => ({ ProcessStrip: () => null }))
// No GPU here: the viewer says so, as a computer without WebGL does.
vi.mock('./twin/TwinViewer', () => ({
  TwinViewer: ({ onUnavailable }: { onUnavailable?: () => void }) => {
    useEffect(() => onUnavailable?.(), [onUnavailable])
    return null
  }
}))

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const PROJECT = 'p1'
const [ARM, ELBOW, CAD, ELBOW_BODY, GRIPPER] = [10, 12, 20, 21, 22].map(uuid)
const IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]

const ELBOW_VIEW: PartView = {
  entity_id: ELBOW,
  name: 'elbow',
  model: null,
  root_id: ARM,
  robot_id: ARM,
  robot_name: 'Rover arm',
  robot_in_graph: true,
  in_graph: true,
  plain: false,
  device_keys: ['usb/elbow'],
  channels: [],
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: null },
  subassembly: null,
  cad_node_id: ELBOW_BODY,
  truncated: false
} as PartView

const wireBody = (id: string, name: string, part: string | null): Record<string, unknown> => ({
  cad_node_id: id,
  name,
  root_id: CAD,
  group_id: null,
  parent_body: null,
  joint_id: null,
  matrix: IDENTITY,
  bbox_min_m: [0, 0, 0],
  bbox_max_m: [0.1, 0.1, 0.1],
  mesh: null,
  reason: 'no_stored_geometry',
  linked_part_id: part
})
const TWIN_WIRE = {
  roots: [{ id: CAD, name: 'Arm assembly', kind: 'cad', robot_id: null, scene_model_id: null }],
  bodies: [wireBody(ELBOW_BODY, 'elbow', ELBOW), wireBody(GRIPPER, 'gripper', null)],
  joints: [],
  groups: [],
  bindings: [],
  links: [],
  synced_at: null,
  cut: 0,
  pinned: false
}

const requestMock = vi.mocked(api.request)
const called = (part: string): string[] =>
  requestMock.mock.calls.map(([path]) => path).filter((path) => path.includes(part))

function answer(path: string, options?: { method?: string }): unknown {
  if (path.includes('/bench/part-views')) return { parts: [ELBOW_VIEW], complete: true }
  if (path.includes('/bench/twin/meshes')) return { queued: 2, ready: 0, refused: 0 }
  if (path.includes('/bench/twin?')) return TWIN_WIRE
  if (path.endsWith('/bench/sessions') && options?.method === 'POST') throw new Error('refused')
  if (path.includes('/bench/runs?')) return { runs: [], next_cursor: null }
  if (path.includes('/bench/telemetry-devices')) return { device_ids: [] }
  if (path.includes('/bench/device-recent')) return { devices: [] }
  return []
}

const scroll = vi.fn()
const original = Element.prototype.scrollIntoView

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  Element.prototype.scrollIntoView = scroll
  useWorkspaceStore.getState().reset()
  useShellStore.getState().reset()
  useBenchFindingFocusStore.getState().resetScope()
  benchSampleRing.reset()
  useBenchLayoutStore.getState().open({ email: null, projectId: 'reset' })
  useBenchLayoutStore.getState().open({ email: null, projectId: PROJECT })
  requestMock.mockImplementation(
    async (path: string, options?: unknown) => answer(path, options as { method?: string }) as never
  )
  vi.mocked(api.requestPage).mockResolvedValue({
    data: [],
    meta: { has_next: false, next_cursor: null }
  } as never)
})

afterEach(() => {
  Element.prototype.scrollIntoView = original
})

function openBench(): HTMLElement {
  const items = [
    { id: ARM, kind: 'robot' as const },
    { id: CAD, kind: 'cad' as const }
  ]
  useBenchLayoutStore.getState().addItems(items, 'show')
  useWorkspaceStore.setState({ linked: true, project: { id: PROJECT, name: 'Rover MK2' } })
  return render(<BenchScreen />).container
}

const twinWindow = (): Promise<HTMLElement> =>
  screen.findByRole('region', { name: TWIN_COPY.title(['Arm assembly']) })

describe('BenchScreen: the Digital twin', () => {
  // State 5 of live-bench.md §12 ("Twin of Arm assembly (gripper design only, …)"): its twin.
  it('reads the twin for the bench roots and parts and draws its window with a slot', async () => {
    openBench()
    const frame = await twinWindow()
    const [read] = called('/bench/twin?')
    expect(read).toContain(`root=${ARM}`)
    expect(read).toContain(`root=${CAD}`)
    expect(read).toContain(`part=${ELBOW}`)
    expect(within(frame).getByText(/^gripper: design only/)).toBeInTheDocument()
    expect(within(frame).getByText(TWIN_COPY.footer)).toBeInTheDocument()
    expect(typeof useBenchLayoutStore.getState().model.twin_at).toBe('number')
    await waitFor(() => expect(called('/bench/twin/meshes')).toHaveLength(1))
  })

  it('says when this computer cannot draw the twin', async () => {
    openBench()
    const frame = await twinWindow()
    // the line comes one step after the frame (the viewer has to fail first): wait for it
    expect(await within(frame).findByText(TWIN_COPY.unavailable)).toBeInTheDocument()
  })

  it('names the cad item by its CAD node in the label and the picker row', async () => {
    const container = openBench()
    await twinWindow()
    const label = container.querySelector('.bench-picker__label')
    await waitFor(() => expect(label).toHaveTextContent('Arm assembly'))
    fireEvent.click(container.querySelector('.bench-picker__trigger') as HTMLElement)
    const rows = [...container.querySelectorAll<HTMLElement>('.bench-picker__name')]
    expect(rows.map((row) => row.textContent)).toContain('Arm assembly')
  })

  it('reads the twin once, with every part, once the part views are known', async () => {
    openBench()
    await twinWindow()
    expect(called('/bench/twin?')).toHaveLength(1)
    expect(scroll).not.toHaveBeenCalled()
  })

  it('lands on the twin window when the cad row is chosen in the picker', async () => {
    const container = openBench()
    const frame = await twinWindow()
    fireEvent.click(container.querySelector('.bench-picker__trigger') as HTMLElement)
    const list = await screen.findByRole('dialog')
    fireEvent.click(within(list).getByRole('button', { name: 'Arm assembly' }))

    expect(scroll).toHaveBeenCalledTimes(1)
    expect(scroll.mock.contexts[0]).toBe(frame)
    expect(frame).toHaveAttribute('data-bench-twin')
  })

  it('posts the start of a kept robot from its Connect button', async () => {
    const container = openBench()
    await twinWindow()
    fireEvent.click(container.querySelector('.bench-picker__trigger') as HTMLElement)
    const connect = await screen.findByRole('button', { name: /^Connect / })
    fireEvent.click(connect)
    await waitFor(() =>
      expect(
        requestMock.mock.calls.some(
          ([path, options]) =>
            path.endsWith('/bench/sessions') && (options as { method?: string })?.method === 'POST'
        )
      ).toBe(true)
    )
  })
})
