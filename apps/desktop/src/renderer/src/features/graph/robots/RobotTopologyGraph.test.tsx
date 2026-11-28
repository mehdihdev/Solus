import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import type { Entity } from '../../../lib/api/resources'
import { readHardwareTopology } from '../../../lib/api/hardwareTopology'
import { useSettingsStore } from '../../../store/settingsStore'
import { useExternalBenchDevices } from '../../bench/useExternalBenchDevices'
import { getSyncMarks } from '../sync/syncApi'
import { RobotTopologyGraph } from './RobotTopologyGraph'

vi.mock('../../../lib/api/hardwareTopology', () => ({ readHardwareTopology: vi.fn() }))
// The sync marks feed the `source changed` badge (P8-34); each test says what is marked.
vi.mock('../sync/syncApi', async (original) => ({
  ...(await original<typeof import('../sync/syncApi')>()),
  getSyncMarks: vi.fn()
}))
const NO_MARKS = { units: [], entity_ids: [], more: false }
// The canvas never polls in a test: each test says what streamed.
vi.mock('../../bench/useExternalBenchDevices', () => ({
  useExternalBenchDevices: vi.fn(() => [])
}))
const entity = (id: string, type = 'part'): Entity => ({
  id,
  name: id,
  type,
  source_key: id,
  domain: 'mechanical'
})
const entities = [
  entity('robot', 'physical_robot'),
  ...['host', 'bus', 'controller', 'downstream', 'motor', 'sensor'].map((id) => entity(id))
]
const topology = {
  robot_id: 'robot',
  roots: ['host'],
  nodes: ['host', 'bus', 'controller', 'downstream', 'motor', 'sensor'].map((id) => ({
    id,
    name: id,
    role:
      id === 'host' || id === 'controller'
        ? 'brain'
        : id === 'bus' || id === 'downstream'
          ? 'bus'
          : 'part',
    brain_kind: id === 'host' ? 'host' : null,
    category: null,
    channel: id === 'controller' ? 'usb_serial' : null,
    software: null,
    presence: null,
    evidence: []
  })),
  edges: [
    ['host', 'bus'],
    ['bus', 'controller'],
    ['controller', 'downstream'],
    ['downstream', 'motor'],
    ['bus', 'sensor']
  ].map(([source, target]) => ({
    id: `${source}-${target}`,
    source,
    target,
    protocol: null,
    address: null
  }))
}
const props = {
  projectId: 'p1',
  entities,
  relations: [],
  positions: {},
  focusedId: null,
  onSelect: vi.fn(),
  onMove: vi.fn()
}
// A card and a wired node answer to the same name.
const enter = (id: string): boolean =>
  fireEvent.doubleClick(screen.getByRole('button', { name: `Select ${id}` }))
const wiredNode = (id: string): HTMLElement => screen.getByTestId(`wired-node-${id}`)
beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(useExternalBenchDevices).mockImplementation(() => [])
  vi.mocked(getSyncMarks).mockResolvedValue(NO_MARKS)
  vi.mocked(readHardwareTopology).mockResolvedValue(
    topology as Awaited<ReturnType<typeof readHardwareTopology>>
  )
})
it('shows a brain as wired and mounts no onboarding card on it (SOLUSDEV-326)', async () => {
  render(<RobotTopologyGraph {...props} />)
  await screen.findByRole('button', { name: 'Zoom into robot' })
  expect(readHardwareTopology).toHaveBeenCalledWith('p1', 'robot', expect.any(AbortSignal))
  enter('robot')
  // Nothing links to this robot, so the wired level holds the diagram and no other region.
  expect(screen.queryByRole('button', { name: 'Connect this computer' })).toBeNull()
  expect(within(screen.getByRole('group', { name: 'robot as wired' })).queryByRole('region')).toBe(
    null
  )
  enter('host')
  enter('bus')
  const controller = within(screen.getByTestId('graph-node-controller'))
  expect(controller.getByText('Channel: usb_serial')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Connect this computer' })).toBeNull()
  expect(controller.queryByRole('region')).toBeNull()
})

it('opens a robot as wired: brains, endpoints, parts, live chips and the design nodes it links to', async () => {
  vi.mocked(useExternalBenchDevices).mockImplementation(() => ['motor'])
  const link = (from: string, to: string, type: string) => ({
    id: `${from}-${to}`,
    type,
    from_entity_id: from,
    to_entity_id: to
  })
  render(
    <RobotTopologyGraph
      {...props}
      entities={[...entities, entity('cad')]}
      relations={[
        link('robot', 'motor', 'contains'),
        link('robot', 'sensor', 'contains'),
        link('motor', 'cad', 'same_as')
      ]}
    />
  )
  await screen.findByRole('button', { name: 'Zoom into robot' })
  enter('robot')
  expect(screen.getByRole('group', { name: 'robot as wired' })).toBeInTheDocument()
  expect(screen.queryByTestId('graph-node-host')).toBeNull()
  expect(wiredNode('host')).toHaveAttribute('data-column', '1')
  expect(wiredNode('host')).toHaveTextContent('host brain')
  expect(wiredNode('controller')).toHaveAttribute('data-column', '2')
  expect(wiredNode('controller')).toHaveTextContent('endpoint · USB')
  expect(wiredNode('motor')).toHaveAttribute('data-column', '3')
  expect(wiredNode('sensor')).toHaveAttribute('data-column', '3')
  // The wire between the two brains and the endpoint's own bus are lines, not nodes.
  expect(screen.queryByTestId('wired-node-bus')).toBeNull()
  expect(screen.queryByTestId('wired-node-downstream')).toBeNull()
  expect(wiredNode('motor').querySelector('.graph-card-badge')).toHaveAttribute(
    'data-badge',
    'live'
  )
  expect(wiredNode('sensor').querySelector('.graph-card-badge')).toBeNull()
  expect(wiredNode('robot')).toHaveAttribute('data-column', '0')
  expect(wiredNode('robot').querySelector('.robot-wired-sub')).toHaveTextContent(
    'robot · 2 parts · not connected'
  )
  const links = within(screen.getByRole('region', { name: 'Design nodes it links to' }))
  expect(links.getByText('cad')).toBeInTheDocument()
  expect(links.getByText('CAD · same as · motor')).toBeInTheDocument()
  // Nothing in the wired level is a card: the navigator's wheel and focus code never see one.
  expect(document.querySelector('.robot-wired [data-node-id]')).toBeNull()
})

it("selects a wired node with its first-parent path and opens a brain's level on double-click", async () => {
  const onSelect = vi.fn()
  render(<RobotTopologyGraph {...props} focusedId="motor" onSelect={onSelect} />)
  await screen.findByRole('button', { name: 'Zoom into robot' })
  enter('robot')
  expect(wiredNode('motor')).toHaveAttribute('aria-pressed', 'true')
  expect(wiredNode('sensor')).toHaveAttribute('aria-pressed', 'false')
  fireEvent.click(screen.getByRole('button', { name: 'Select motor' }))
  expect(onSelect.mock.calls.at(-1)?.[0]).toMatchObject({ id: 'motor' })
  expect(onSelect.mock.calls.at(-1)?.[1].map((step: { entity: Entity }) => step.entity.id)).toEqual(
    ['robot', 'host', 'bus', 'controller', 'downstream']
  )
  enter('host')
  expect(screen.getByTestId('graph-node-bus')).toBeInTheDocument()
  expect(screen.queryByRole('group', { name: 'robot as wired' })).toBeNull()
})

it('keeps the keyboard on the wired level: focus lands on a wired node, and ← goes back up', async () => {
  render(<RobotTopologyGraph {...props} />)
  await screen.findByRole('button', { name: 'Zoom into robot' })
  fireEvent.keyDown(screen.getByRole('button', { name: 'Select robot' }), { key: 'ArrowRight' })
  expect(wiredNode('robot')).toHaveFocus()
  fireEvent.keyDown(wiredNode('motor'), { key: 'ArrowLeft' })
  expect(screen.queryByRole('group', { name: 'robot as wired' })).toBeNull()
  expect(screen.getByTestId('graph-node-robot')).toBeInTheDocument()
})

it('says how the robot was drawn only in Guide mode', async () => {
  const note = /Taken from what was onboarded/
  useSettingsStore.setState({ solMode: 'Expert' })
  const view = render(<RobotTopologyGraph {...props} />)
  await screen.findByRole('button', { name: 'Zoom into robot' })
  enter('robot')
  expect(screen.queryByText(note)).toBeNull()
  act(() => useSettingsStore.setState({ solMode: 'Guide' }))
  expect(screen.getByText(note)).toBeInTheDocument()
  view.unmount()
})
it('reports unavailable topology without concealing existing parts', async () => {
  vi.mocked(readHardwareTopology).mockRejectedValue(new Error('offline'))
  render(<RobotTopologyGraph {...props} />)
  expect(await screen.findByRole('alert')).toHaveTextContent('Topology unavailable')
  expect(screen.getByTestId('graph-node-motor')).toBeInTheDocument()
})
it('discards a late response after changing projects', async () => {
  let resolve!: (value: Awaited<ReturnType<typeof readHardwareTopology>>) => void
  vi.mocked(readHardwareTopology).mockImplementationOnce(
    () =>
      new Promise((done) => {
        resolve = done
      })
  )
  const view = render(<RobotTopologyGraph {...props} />)
  view.rerender(<RobotTopologyGraph {...props} projectId="p2" entities={[]} />)
  await act(async () => resolve(topology as Awaited<ReturnType<typeof readHardwareTopology>>))
  expect(screen.queryByRole('button', { name: 'Zoom into robot' })).not.toBeInTheDocument()
  expect(screen.queryByTestId('graph-node-host')).not.toBeInTheDocument()
})

it('recovers an unavailable topology on explicit retry and reports unknown software honestly', async () => {
  vi.mocked(readHardwareTopology).mockRejectedValueOnce(new Error('offline'))
  render(<RobotTopologyGraph {...props} />)
  fireEvent.click(await screen.findByRole('button', { name: 'Retry topology' }))
  await screen.findByRole('button', { name: 'Zoom into robot' })
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  // The wired robot says what each node is; a brain's card still says what is unknown about it.
  enter('robot')
  enter('host')
  enter('bus')
  expect(screen.getByText('Software: unknown')).toBeInTheDocument()
})

it('enters either robot through one shared host identity and keeps downstream buses scoped', async () => {
  const second = {
    ...topology,
    robot_id: 'robot-two',
    nodes: topology.nodes.filter((node) => ['host', 'bus', 'sensor'].includes(node.id)),
    edges: topology.edges.filter((edge) => edge.target === 'bus' || edge.target === 'sensor')
  }
  const first = {
    ...topology,
    nodes: topology.nodes.filter((node) => node.id !== 'sensor'),
    edges: topology.edges.filter((edge) => edge.target !== 'sensor')
  }
  vi.mocked(readHardwareTopology).mockImplementation(
    async (_project, robot) =>
      (robot === 'robot-two' ? second : first) as Awaited<ReturnType<typeof readHardwareTopology>>
  )
  const onSelect = vi.fn()
  render(
    <RobotTopologyGraph
      {...props}
      entities={[...entities, entity('robot-two', 'physical_robot')]}
      onSelect={onSelect}
    />
  )
  // The wheel only enters a node whose children are indexed. The zoom affordance can paint
  // before the effect that re-binds the wheel listener to the new index runs (slow CI), so
  // keep wheeling the card until the wired level opens.
  await screen.findByRole('button', { name: 'Zoom into robot-two' })
  await waitFor(() => {
    const card = screen.queryByRole('button', { name: 'Select robot-two' })
    if (card && !screen.queryByTestId('wired-node-host')) fireEvent.wheel(card, { deltaY: -100 })
    expect(screen.getAllByTestId('wired-node-host')).toHaveLength(1)
  })
  expect(wiredNode('sensor')).toBeInTheDocument()
  expect(screen.queryByTestId('wired-node-controller')).toBeNull()
  enter('host')
  enter('bus')
  expect(screen.getByTestId('graph-node-sensor')).toBeInTheDocument()
  expect(screen.queryByTestId('graph-node-controller')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Select sensor' }))
  expect(onSelect.mock.calls.at(-1)?.[1].map((step: { entity: Entity }) => step.entity.id)).toEqual(
    ['robot-two', 'host', 'bus']
  )
  fireEvent.click(screen.getByRole('button', { name: 'Zoom out (Esc)' }))
  fireEvent.click(screen.getByRole('button', { name: 'Zoom out (Esc)' }))
  fireEvent.click(screen.getByRole('button', { name: 'Zoom out (Esc)' }))
  enter('robot')
  expect(wiredNode('controller')).toBeInTheDocument()
  expect(screen.queryByTestId('wired-node-sensor')).toBeNull()
  enter('host')
  enter('bus')
  expect(screen.getByTestId('graph-node-controller')).toBeInTheDocument()
  expect(screen.queryByTestId('graph-node-sensor')).not.toBeInTheDocument()
})

it('reveals a target in another robot while a shared-host scope is active', async () => {
  const second = {
    ...topology,
    robot_id: 'robot-two',
    nodes: topology.nodes.filter((node) => ['host', 'bus', 'sensor'].includes(node.id)),
    edges: topology.edges.filter((edge) => edge.target === 'bus' || edge.target === 'sensor')
  }
  const first = {
    ...topology,
    nodes: topology.nodes.filter((node) => node.id !== 'sensor'),
    edges: topology.edges.filter((edge) => edge.target !== 'sensor')
  }
  vi.mocked(readHardwareTopology).mockImplementation(
    async (_project, robot) =>
      (robot === 'robot-two' ? second : first) as Awaited<ReturnType<typeof readHardwareTopology>>
  )
  const onSelect = vi.fn()
  const combined = [...entities, entity('robot-two', 'physical_robot')]
  const view = render(<RobotTopologyGraph {...props} entities={combined} onSelect={onSelect} />)
  await screen.findByRole('button', { name: 'Zoom into robot-two' })
  enter('robot')
  enter('host')
  enter('bus')
  expect(screen.queryByTestId('graph-node-sensor')).not.toBeInTheDocument()
  view.rerender(
    <RobotTopologyGraph
      {...props}
      entities={combined}
      onSelect={onSelect}
      reveal={{ entityId: 'sensor', sequence: 1 }}
    />
  )
  expect(await screen.findByTestId('graph-node-sensor')).toBeInTheDocument()
  expect(screen.queryByTestId('graph-node-controller')).not.toBeInTheDocument()
  expect(onSelect.mock.calls.at(-1)?.[1].map((step: { entity: Entity }) => step.entity.id)).toEqual(
    ['robot-two', 'host', 'bus']
  )
})

it('draws a part on two brains once, with a line from each', async () => {
  const dag = {
    robot_id: 'robot',
    roots: ['controller', 'downstream'],
    nodes: [
      ['controller', 'brain'],
      ['bus', 'bus'],
      ['downstream', 'brain'],
      ['sensor', 'part']
    ].map(([id, role]) => ({ id, name: id, role, brain_kind: role === 'brain' ? 'mcu' : null })),
    edges: [
      ['controller', 'bus'],
      ['bus', 'sensor'],
      ['downstream', 'sensor']
    ].map(([source, target]) => ({ id: `${source}-${target}`, source, target }))
  }
  vi.mocked(readHardwareTopology).mockResolvedValue(
    dag as Awaited<ReturnType<typeof readHardwareTopology>>
  )
  render(<RobotTopologyGraph {...props} />)
  await screen.findByRole('button', { name: 'Zoom into robot' })
  enter('robot')
  expect(wiredNode('controller')).toHaveAttribute('data-column', '1')
  expect(wiredNode('downstream')).toHaveAttribute('data-column', '1')
  expect(screen.getAllByTestId('wired-node-sensor')).toHaveLength(1)
  const lines = [...document.querySelectorAll('path[data-to="sensor"]')]
  expect(lines.map((line) => line.getAttribute('data-from')).sort()).toEqual(['bus', 'downstream'])
})

// SOLUSDEV-326 P4: nothing on the canvas groups hardware by category.
it('offers no hardware category filter', async () => {
  vi.mocked(readHardwareTopology).mockResolvedValue({
    ...topology,
    nodes: topology.nodes.map((node) => ({
      ...node,
      category: node.id === 'motor' ? 'actuators' : null
    }))
  } as Awaited<ReturnType<typeof readHardwareTopology>>)
  render(<RobotTopologyGraph {...props} />)
  await screen.findByRole('button', { name: 'Zoom into robot' })
  expect(screen.queryByRole('group', { name: 'Hardware categories' })).toBeNull()
  expect(screen.queryByRole('button', { name: 'Actuators / motors' })).toBeNull()
})

it('reads no topology for a robot that is not in the graph', async () => {
  const hidden = { ...entity('hidden', 'physical_robot'), properties: { in_graph: false } }
  render(<RobotTopologyGraph {...props} entities={[...entities, hidden]} />)
  await screen.findByRole('button', { name: 'Zoom into robot' })
  expect(readHardwareTopology).toHaveBeenCalledTimes(1)
  expect(readHardwareTopology).not.toHaveBeenCalledWith('p1', 'hidden', expect.any(AbortSignal))
})

it('says what a robot is on its card and shows live while a part of it streams', async () => {
  vi.mocked(useExternalBenchDevices).mockImplementation(() => ['motor'])
  render(
    <RobotTopologyGraph
      {...props}
      relations={[{ id: 'own', type: 'contains', from_entity_id: 'robot', to_entity_id: 'motor' }]}
    />
  )
  await screen.findByRole('button', { name: 'Zoom into robot' })
  const card = screen.getByTestId('graph-node-robot')
  expect(card.querySelector('.graph-node-meta')).toHaveTextContent('robot · 1 part · not connected')
  expect(within(card).queryByRole('button', { name: /^Open / })).toBeNull()
  expect(card.querySelector('.graph-card-badge')).toHaveAttribute('data-badge', 'live')
  expect(useExternalBenchDevices).toHaveBeenLastCalledWith('p1', true)
})

it('marks a hardware brain card brain, even while it streams', async () => {
  vi.mocked(readHardwareTopology).mockRejectedValue(new Error('offline'))
  vi.mocked(useExternalBenchDevices).mockImplementation(() => ['host'])
  render(
    <RobotTopologyGraph
      {...props}
      entities={entities.map((item) =>
        item.id === 'host' ? { ...item, type: 'hardware_brain' } : item
      )}
    />
  )
  await screen.findByRole('alert')
  expect(screen.getByTestId('graph-node-host').querySelector('.graph-card-badge')).toHaveAttribute(
    'data-badge',
    'brain'
  )
})

it('marks a card whose entity is in a marked unit `source changed`, over brain and live', async () => {
  vi.mocked(readHardwareTopology).mockRejectedValue(new Error('offline'))
  vi.mocked(useExternalBenchDevices).mockImplementation(() => ['host', 'motor'])
  vi.mocked(getSyncMarks).mockResolvedValue({
    units: [
      {
        source_id: 's1',
        unit_key: 'doc1',
        at: '2026-11-20T10:00:00Z',
        via: 'webhook',
        policy: 'tell_me'
      }
    ],
    entity_ids: ['host', 'motor'],
    more: false
  })
  render(
    <RobotTopologyGraph
      {...props}
      entities={entities.map((item) =>
        item.id === 'host' ? { ...item, type: 'hardware_brain' } : item
      )}
    />
  )
  await screen.findByRole('alert')
  const badge = (id: string): Element | null =>
    screen.getByTestId(`graph-node-${id}`).querySelector('.graph-card-badge')

  await waitFor(() => expect(badge('host')).toHaveAttribute('data-badge', 'source changed'))
  expect(badge('motor')).toHaveAttribute('data-badge', 'source changed')
  expect(badge('sensor')).toBeNull()
  expect(getSyncMarks).toHaveBeenCalledWith('p1')
})

// The live poll answers every 5 s: an answer that changes nothing must draw nothing again.
it('re-renders no card when the view re-renders with nothing new', async () => {
  const probe = vi.fn(() => null)
  const view = render(<RobotTopologyGraph {...props} renderContent={probe} />)
  await screen.findByRole('button', { name: 'Zoom into robot' })
  const drawn = probe.mock.calls.length
  expect(drawn).toBeGreaterThan(0)
  view.rerender(<RobotTopologyGraph {...props} renderContent={probe} />)
  expect(probe).toHaveBeenCalledTimes(drawn)
})
