// The Workspace CAD node panel (SOLUSDEV-330 P8-19, spec 1.17; docs/wireflows/workspace.md
// "CAD node panel"): the head's counts come from one twin read of the node as a `cad` root,
// Inside lists its `part_of` children from the neighbourhood already fetched, Live Bench queues
// the node, and the connections stay below. Names are ingested text and render as text.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { Entity, Relation } from '../../../lib/api/resources'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import type { Twin, TwinBody, TwinJoint } from '../../bench/twin/twin.types'
import { useFocusStore } from '../../workspace/focusStore'
import { CadNodePanel } from './CadNodePanel'

const getTwin = vi.hoisted(() => vi.fn())
vi.mock('../../bench/twin/twinApi', () => ({ getTwin }))

const node = (over: Partial<Entity>): Entity => ({
  id: 'asm',
  type: 'part',
  domain: 'mechanical',
  name: 'Arm assembly',
  source_key: 'cad:asm',
  source_id: 's1',
  origin: 'connector',
  properties: { is_assembly: true },
  ...over
})
const ASM = node({})

const body = (id: string): TwinBody => ({
  cadNodeId: id,
  name: id,
  rootId: 'asm',
  groupId: null,
  parentBody: null,
  jointId: null,
  matrix: Array.from({ length: 16 }, () => 0),
  bboxMinM: null,
  bboxMaxM: null,
  mesh: null,
  reason: 'preparing',
  linkedPartId: null
})
const joint = (id: string): TwinJoint => ({
  id,
  kind: 'revolute',
  parentBody: 'b0',
  childBody: 'b1',
  axis: [0, 0, 1],
  originM: [0, 0, 0],
  fromMateOrder: true
})
const twinOf = (bodies: number, joints: number, cut = 0): Twin => ({
  roots: [{ id: 'asm', name: 'Arm assembly', kind: 'cad', robotId: null, sceneModelId: null }],
  bodies: Array.from({ length: bodies }, (_, i) => body(`b${i}`)),
  joints: Array.from({ length: joints }, (_, i) => joint(`j${i}`)),
  groups: [],
  bindings: [],
  links: [],
  syncedAt: null,
  cut,
  pinned: false
})

const partOf = (child: string, parent = 'asm'): Relation => ({
  id: `po-${child}`,
  type: 'part_of',
  from_entity_id: child,
  to_entity_id: parent
})

function neighbourhood(entities: readonly Entity[], edges: readonly Relation[]): void {
  useWorkspaceStore.setState({ linked: true, project: { id: 'p1', name: 'Rover' } })
  useFocusStore.setState({
    focusedEntityId: 'asm',
    status: 'ready',
    cache: { 'p1:asm@1': { entities: [ASM, ...entities], edges: [...edges], truncated: false } }
  })
}

function mount(onShow?: (entity: Entity) => void, entity: Entity = ASM): void {
  render(
    <CadNodePanel
      projectId="p1"
      entity={entity}
      findings={new Map()}
      onReveal={vi.fn()}
      onShow={onShow}
    />
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  useWorkspaceStore.getState().reset()
  useFocusStore.getState().reset()
  // Unanswered unless a case answers it: the head's line is the only thing the read changes.
  getTwin.mockReturnValue(new Promise<Twin>(() => undefined))
})

describe('CadNodePanel — head', () => {
  it('reads the counts once the twin read of the node answers, and nothing before', async () => {
    let answer: (twin: Twin) => void = () => undefined
    getTwin.mockReturnValue(new Promise<Twin>((resolve) => (answer = resolve)))
    mount()
    expect(screen.getByRole('heading', { level: 2, name: 'Arm assembly' })).toBeInTheDocument()
    expect(screen.queryByText(/bodies|body ·/)).toBeNull()
    expect(getTwin).toHaveBeenCalledTimes(1)
    expect(getTwin).toHaveBeenCalledWith('p1', ['asm'], [])
    answer(twinOf(12, 5, 2))
    expect(await screen.findByText('14 bodies · 5 joints')).toBeInTheDocument()
  })

  it('says one body and one joint in the singular', async () => {
    getTwin.mockResolvedValue(twinOf(1, 1))
    mount()
    expect(await screen.findByText('1 body · 1 joint')).toBeInTheDocument()
  })

  it('draws no counts line when the twin read is refused', async () => {
    getTwin.mockRejectedValue(new Error('refused'))
    mount()
    await waitFor(() => expect(getTwin).toHaveBeenCalled())
    await Promise.resolve()
    expect(screen.queryByText(/joints?$/)).toBeNull()
  })

  it('makes no twin read without a project', () => {
    render(<CadNodePanel projectId={null} entity={ASM} findings={new Map()} onReveal={vi.fn()} />)
    expect(getTwin).not.toHaveBeenCalled()
  })
})

// P11-B item 5: the hardware linked to a child is two hops from the node, outside the depth-1
// neighbourhood; the panel's own twin read names it on the child's body (viewer-scoped).
describe('CadNodePanel — Inside, linked through the twin read', () => {
  it('marks a child whose body the twin read links to a visible part', async () => {
    const servoA = node({ id: 'c1', name: 'STS3215_03a:1__Body1', properties: {} })
    const servoB = node({ id: 'c2', name: 'STS3215_03a:1__Body1', properties: {} })
    neighbourhood([servoA, servoB], [partOf('c1'), partOf('c2')])
    const twin = twinOf(0, 0)
    getTwin.mockResolvedValue({
      ...twin,
      bodies: [{ ...body('c1'), linkedPartId: 'hw1' }, body('c2')]
    })
    mount()
    const inside = screen.getByRole('region', { name: 'Inside' })
    await waitFor(() =>
      expect(inside.querySelectorAll('li')[0]).toHaveTextContent('joint · linked to hardware')
    )
    expect(inside.querySelectorAll('li')[1]).not.toHaveTextContent('linked to hardware')
  })
})

describe('CadNodePanel — Inside', () => {
  it('lists the part_of children from the neighbourhood and marks one linked to hardware', () => {
    const shoulder = node({ id: 'c1', name: 'shoulder_link', properties: {} })
    const forearm = node({ id: 'c2', name: 'forearm', properties: {} })
    const motor = node({
      id: 'hw1',
      domain: 'project',
      name: 'elbow motor',
      origin: 'manual',
      source_id: null,
      properties: { robot_id: 'r1' }
    })
    neighbourhood(
      [shoulder, forearm, motor],
      [
        partOf('c1'),
        partOf('c2'),
        { id: 'sa1', type: 'same_as', from_entity_id: 'hw1', to_entity_id: 'c1' }
      ]
    )
    mount()
    const inside = screen.getByRole('region', { name: 'Inside' })
    expect(inside).toHaveTextContent('Inside · 2')
    const rows = inside.querySelectorAll('li')
    expect(rows).toHaveLength(2)
    expect(rows[0]).toHaveTextContent('shoulder_link')
    expect(rows[0]).toHaveTextContent('joint · linked to hardware')
    expect(rows[1]).toHaveTextContent('forearm')
    expect(rows[1]).not.toHaveTextContent('linked to hardware')
  })

  it('does not call a same_as to another CAD node hardware', () => {
    const child = node({ id: 'c1', name: 'shoulder_link', properties: {} })
    const twin = node({ id: 'c9', name: 'shoulder copy', source_id: 's2', properties: {} })
    neighbourhood(
      [child, twin],
      [partOf('c1'), { id: 'sa', type: 'same_as', from_entity_id: 'c1', to_entity_id: 'c9' }]
    )
    mount()
    expect(screen.getByRole('region', { name: 'Inside' })).not.toHaveTextContent('hardware')
  })

  it('draws at most 64 rows and says how many more the Workspace holds', () => {
    const children = Array.from({ length: 70 }, (_, i) =>
      node({ id: `c${i}`, name: `link ${i}`, properties: {} })
    )
    neighbourhood(
      children,
      children.map((child) => partOf(child.id))
    )
    mount()
    const inside = screen.getByRole('region', { name: 'Inside' })
    expect(inside).toHaveTextContent('Inside · 70')
    expect(inside.querySelectorAll('li')).toHaveLength(64)
    expect(inside).toHaveTextContent('and 6 more in the Workspace')
  })

  it('is not drawn when the node has no children, nor counts its parent', () => {
    const top = node({ id: 'top', name: 'Robot', properties: {} })
    neighbourhood([top], [partOf('asm', 'top')])
    mount()
    expect(screen.queryByRole('region', { name: 'Inside' })).toBeNull()
  })
})

describe('CadNodePanel — Live Bench', () => {
  it('shows the button and the line, and the button hands the node on', () => {
    const onShow = vi.fn()
    mount(onShow)
    const section = screen.getByRole('region', { name: 'Live Bench' })
    expect(section).toHaveTextContent(
      'Shows this node as the twin. Parts with hardware on the bench go live and the rest stay grey. Nothing is loaded or uploaded.'
    )
    fireEvent.click(screen.getByRole('button', { name: 'Show on Live Bench' }))
    expect(onShow).toHaveBeenCalledWith(ASM)
  })

  it('is not drawn without a way to open the bench', () => {
    mount()
    expect(screen.queryByRole('region', { name: 'Live Bench' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Show on Live Bench' })).toBeNull()
  })
})

describe('CadNodePanel — connections and text', () => {
  it('still draws the connections of the node', () => {
    const child = node({ id: 'c1', name: 'shoulder_link', properties: {} })
    neighbourhood([child], [partOf('c1')])
    mount()
    expect(screen.getByText('CONNECTIONS · 1')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Reveal shoulder_link' })).toBeInTheDocument()
  })

  it('says the neighbourhood could not load, once', () => {
    useWorkspaceStore.setState({ linked: true, project: { id: 'p1', name: 'Rover' } })
    useFocusStore.setState({ focusedEntityId: 'asm', status: 'error', error: 'timed out' })
    mount()
    expect(screen.getAllByText(/Could not load the neighbourhood/)).toHaveLength(1)
  })

  it('renders names as text', () => {
    const evil = '<img src=x onerror=alert(1)>'
    const child = node({ id: 'c1', name: evil, properties: {} })
    neighbourhood([child], [partOf('c1')])
    const { container } = render(
      <CadNodePanel
        projectId="p1"
        entity={node({ name: evil })}
        findings={new Map()}
        onReveal={vi.fn()}
      />
    )
    expect(container.querySelector('img')).toBeNull()
    expect(screen.getByRole('heading', { level: 2, name: evil })).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Inside' })).toHaveTextContent(evil)
  })
})
