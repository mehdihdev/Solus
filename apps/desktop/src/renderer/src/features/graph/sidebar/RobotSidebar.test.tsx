// The robot side panel (SOLUSDEV-326 P4, Design B1): the head (name, chips, facts), then only
// the sections the snapshot and the per-robot reads can fill: Parts, Config, Calibration,
// Live Bench, In this workspace, Pending suggestions, and the two-step delete last.
import { beforeEach, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import * as api from '../../../lib/api/physicalRobots'
import * as hardwareApi from '../../../lib/api/hardware'
import * as topologyApi from '../../../lib/api/hardwareTopology'
import * as resources from '../../../lib/api/resources'
import type { Entity, Relation } from '../../../lib/api/resources'
import { ApiError } from '../../../lib/api/envelope.types'
import { useAuthStore } from '../../../store/authStore'
import { useSettingsStore } from '../../../store/settingsStore'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { useDeviceStore } from '../../hardware/deviceStore'
import { useSolSidebarStore } from '../../sol/sidebar/solSidebarStore'
import { useSolChat, type SolChat } from '../../sol/useSolChat'
import { usePhysicalRobots } from '../robots/usePhysicalRobots'

vi.mock('../../../lib/api/physicalRobots', () => ({
  createPhysicalRobot: vi.fn(),
  renamePhysicalRobot: vi.fn(),
  deletePhysicalRobot: vi.fn()
}))
vi.mock('../../../lib/api/hardware', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../lib/api/hardware')>()),
  listHardwareSuggestions: vi.fn(),
  acceptHardwareSuggestion: vi.fn(),
  rejectHardwareSuggestion: vi.fn(),
  getHardwareConfig: vi.fn(),
  getEntityHardwareConfig: vi.fn(),
  setInGraph: vi.fn()
}))
vi.mock('../../../lib/api/hardwareTopology', () => ({ readHardwareTopology: vi.fn() }))
vi.mock('../../../lib/api/resources', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../lib/api/resources')>()),
  listBenchSessions: vi.fn()
}))
vi.mock('../hardware/HardwareConfigPanel', () => ({
  HardwareConfigPanel: (p: { entityId: string }) => (
    <section aria-label="Entity hardware configuration" data-entity={p.entityId} />
  )
}))
vi.mock('../../sol/useSolChat', () => ({ useSolChat: vi.fn() }))
vi.mock('../../sol/sidebar/sidebarEvents', () => ({ reportSidebarToggled: vi.fn() }))

const robot: Entity = {
  id: 'robot-1',
  project_id: 'p1',
  name: 'Rover',
  type: 'physical_robot',
  domain: 'project',
  source_key: '',
  source_id: null,
  origin: 'manual',
  version: 1
}
// A legacy row only: migration a32600000001 retired every category node.
const sensors: Entity = {
  ...robot,
  id: 'cat-sensors',
  name: 'Sensors',
  type: 'robot_category',
  properties: { robot_id: robot.id, category: 'sensors' }
}
const imu: Entity = {
  ...robot,
  id: 'imu',
  name: 'Wrist IMU',
  type: 'sensor',
  domain: 'electrical',
  source_key: 'usb:abc/1',
  properties: { model: 'BNO055' }
}
const motor: Entity = {
  ...robot,
  id: 'motor',
  name: 'Drive motor',
  type: 'motor',
  domain: 'mechanical',
  source_key: null,
  properties: { model: 'Feetech STS3215' }
}
const contains = (from: Entity, to: Entity): Relation => ({
  id: `${from.id}>${to.id}`,
  type: 'contains',
  from_entity_id: from.id,
  to_entity_id: to.id
})
// Reads are cached per snapshot array, so every test gets a fresh one (see beforeEach).
let ENTITIES: Entity[] = []
const RELATIONS = [contains(robot, imu), contains(robot, motor)]
const suggestion = (
  over: Partial<hardwareApi.HardwareSuggestion>
): hardwareApi.HardwareSuggestion => ({
  id: 's-1',
  subject_ref: 'usb:abc',
  subject_kind: 'device',
  candidate_robot_id: robot.id,
  confidence: 0.8,
  tier: 'high',
  evidence: [],
  reason: 'Six servos answered on the bus.',
  status: 'pending',
  created_at: '',
  decided_at: null,
  ...over
})
const device = (bound_to: string): hardwareApi.DetectedDeviceOut => ({
  transport: 'usb_serial',
  device_ref: 'usb:abc',
  identity: null,
  level: 'usb' as hardwareApi.DetectedDeviceOut['level'],
  board: null,
  board_class: null,
  mcu_known: false,
  confidence: 1,
  evidence: [],
  ambiguous: false,
  last_seen_path: null,
  bound_to
})
const ownConfig = (
  config: hardwareApi.EntityHardwareConfigOut['config'] = null
): hardwareApi.EntityHardwareConfigOut => ({
  entry_id: 'e1',
  entity_id: robot.id,
  version: 4,
  config
})

const changed = vi.fn()
const reveal = vi.fn()
const showOnBench = vi.fn()
const send = vi.fn()
function Harness({
  entities = ENTITIES,
  relations = RELATIONS,
  selected = robot.id,
  bench = false
}: {
  entities?: Entity[]
  relations?: Relation[]
  selected?: string
  bench?: boolean
}): React.JSX.Element {
  const projectId = useWorkspaceStore((state) => state.project?.id ?? null)
  const robots = usePhysicalRobots(
    projectId,
    changed,
    reveal,
    entities,
    relations,
    bench ? showOnBench : undefined
  )
  const entity = entities.find((candidate) => candidate.id === selected)
  return <>{entity && robots.renderSidebar(entity)}</>
}
function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((done) => {
    resolve = done
  })
  return { promise, resolve }
}
const SECTIONS = [
  'Parts',
  'Config',
  'Calibration',
  'Live Bench',
  'In this workspace',
  'Pending suggestions'
]
const READS = [
  hardwareApi.listHardwareSuggestions,
  hardwareApi.getHardwareConfig,
  hardwareApi.getEntityHardwareConfig,
  topologyApi.readHardwareTopology
]

beforeEach(() => {
  vi.resetAllMocks()
  ENTITIES = [robot, imu, motor]
  useAuthStore.setState({ status: 'authenticated', user: { email: 'robot@example.invalid' } })
  useWorkspaceStore.setState({ linked: true, project: { id: 'p1', name: 'Rover' } })
  useSettingsStore.setState({ solMode: 'Guide' })
  useDeviceStore.getState().reset()
  useSolSidebarStore.getState().reset()
  vi.mocked(useSolChat).mockReturnValue({ send } as unknown as SolChat)
  vi.mocked(hardwareApi.listHardwareSuggestions).mockResolvedValue([])
  vi.mocked(hardwareApi.getHardwareConfig).mockRejectedValue(new ApiError(404, 'not_found', 'No'))
  vi.mocked(hardwareApi.getEntityHardwareConfig).mockRejectedValue(
    new ApiError(404, 'not_found', 'No')
  )
  vi.mocked(topologyApi.readHardwareTopology).mockRejectedValue(new Error('down'))
  vi.mocked(api.renamePhysicalRobot).mockResolvedValue({ ...robot, name: 'Scout', version: 2 })
  vi.mocked(api.deletePhysicalRobot).mockResolvedValue({
    deleted_entity_id: robot.id,
    retained_part_ids: [motor.id]
  })
})

it('heads the panel with the name, the Robot and status chips and its facts', async () => {
  vi.mocked(topologyApi.readHardwareTopology).mockResolvedValue({
    robot_id: robot.id,
    roots: ['pi'],
    nodes: [{ id: 'pi', name: 'pi', role: 'brain', brain_kind: 'onboard' }],
    edges: []
  })
  render(<Harness />)
  expect(screen.getByRole('heading', { name: 'Rover' })).toBeInTheDocument()
  expect(screen.getByText('Robot')).toBeInTheDocument()
  const chip = screen.getByText('Not connected')
  expect(chip).toHaveAttribute('data-status', 'not_connected')
  expect(await screen.findByText('robot · 2 parts · 1 brain')).toBeInTheDocument()
  expect(topologyApi.readHardwareTopology).toHaveBeenCalledExactlyOnceWith('p1', robot.id)
  act(() => useDeviceStore.setState({ projectId: 'p1', devices: [device(robot.id)] }))
  expect(screen.getByText('Connected')).toHaveAttribute('data-status', 'connected')
  // Another project's rows say nothing about this robot.
  act(() => useDeviceStore.setState({ projectId: 'p2' }))
  expect(screen.getByText('Not connected')).toBeInTheDocument()
})

it('lists each part with a status dot, its name and "<model> · <status>"', () => {
  useDeviceStore.setState({ projectId: 'p1', devices: [device(motor.id)] })
  render(<Harness />)
  const parts = screen.getByRole('region', { name: 'Parts' })
  expect(within(parts).getByRole('heading', { level: 3 })).toHaveTextContent('Parts · 2')
  const rows = within(parts).getAllByRole('listitem')
  expect(rows.map((row) => row.textContent)).toEqual([
    'Wrist IMUBNO055 · not connected',
    'Drive motorFeetech STS3215 · connected'
  ])
  expect(rows[0].querySelector('.hw-dot-not_connected')).not.toBeNull()
  expect(rows[1].querySelector('.hw-dot-connected')).not.toBeNull()
  // Rows are plain: no reveal buttons, no provenance tags.
  expect(within(parts).queryByRole('button')).toBeNull()
})

it('renders no section it has no data for', async () => {
  vi.mocked(hardwareApi.listHardwareSuggestions).mockRejectedValue(new Error('down'))
  render(<Harness entities={[robot]} relations={[]} />)
  await waitFor(() => expect(topologyApi.readHardwareTopology).toHaveBeenCalledOnce())
  await act(async () => {})
  for (const name of SECTIONS) expect(screen.queryByRole('region', { name })).toBeNull()
  expect(screen.getByText('robot · 0 parts')).toBeInTheDocument()
  expect(screen.queryByText(/No pending suggestions/)).toBeNull()
})

it('names the .solus entry and its version, and Open shows its editor for this robot', async () => {
  vi.mocked(hardwareApi.getEntityHardwareConfig).mockResolvedValue(ownConfig())
  render(<Harness />)
  const config = await screen.findByRole('region', { name: 'Config' })
  expect(
    within(config).getByText('.solus / environment / hardware · version 4')
  ).toBeInTheDocument()
  const note = 'Identity, bus map, channels, limits. Each value says who set it.'
  expect(within(config).getByText(note)).toBeInTheDocument()
  act(() => useSettingsStore.setState({ solMode: 'Expert' }))
  expect(within(config).queryByText(note)).toBeNull()
  expect(screen.queryByRole('region', { name: 'Entity hardware configuration' })).toBeNull()
  await userEvent.click(within(config).getByRole('button', { name: 'Open' }))
  expect(screen.getByRole('region', { name: 'Entity hardware configuration' })).toHaveAttribute(
    'data-entity',
    robot.id
  )
  await userEvent.click(within(config).getByRole('button', { name: 'Close' }))
  expect(screen.queryByRole('region', { name: 'Entity hardware configuration' })).toBeNull()
})

it('keeps an open Config editor open while the graph snapshot refreshes', async () => {
  vi.mocked(hardwareApi.getEntityHardwareConfig).mockResolvedValue(ownConfig())
  const view = render(<Harness />)
  const config = await screen.findByRole('region', { name: 'Config' })
  await userEvent.click(within(config).getByRole('button', { name: 'Open' }))
  const editor = screen.getByRole('region', { name: 'Entity hardware configuration' })
  view.rerender(<Harness entities={[...ENTITIES]} />)
  expect(screen.getByRole('region', { name: 'Entity hardware configuration' })).toBe(editor)
  await waitFor(() => expect(hardwareApi.getEntityHardwareConfig).toHaveBeenCalledTimes(2))
  expect(screen.getByRole('region', { name: 'Entity hardware configuration' })).toBe(editor)
  expect(
    within(screen.getByRole('region', { name: 'Config' })).getByRole('button', { name: 'Close' })
  ).toBeInTheDocument()
})

it('shows no Config section for a robot with no .solus entry yet', async () => {
  vi.mocked(hardwareApi.getEntityHardwareConfig).mockResolvedValue({
    ...ownConfig(),
    entry_id: null
  })
  render(<Harness />)
  await waitFor(() => expect(hardwareApi.getEntityHardwareConfig).toHaveBeenCalledOnce())
  await act(async () => {})
  expect(screen.queryByRole('region', { name: 'Config' })).toBeNull()
})

it('says who set the calibration, and Recalibrate asks SOL in a turn that confirms every change', async () => {
  vi.mocked(hardwareApi.getHardwareConfig).mockResolvedValue({
    entry_id: 'entry',
    robot_entity_id: robot.id,
    config: {
      schema_version: 1,
      robot_entity_id: robot.id,
      parts: {
        imu: {
          lifecycle: 'planned',
          calibration: {
            mode: 'degrees',
            values: { range_min: 0, range_max: 4095 },
            owner: 'solus'
          }
        },
        motor: { lifecycle: 'planned' }
      },
      provenance: {
        'parts.imu.calibration.values.offset': { by: 'user' },
        'parts.imu.calibration.mode': { by: 'user' },
        'parts.imu': { by: 'sol' },
        'parts.imu.lifecycle': { by: 'detected' },
        'parts.motor.calibration.mode': { by: 'repo' }
      }
    }
  })
  render(<Harness />)
  const calibration = await screen.findByRole('region', { name: 'Calibration' })
  expect(within(calibration).getByText('Saved · set by hand, set by SOL')).toBeInTheDocument()
  expect(hardwareApi.getHardwareConfig).toHaveBeenCalledExactlyOnceWith('p1', robot.id)
  await userEvent.click(within(calibration).getByRole('button', { name: 'Recalibrate' }))
  expect(useSolChat).toHaveBeenCalledWith('p1', 'hardware')
  expect(send).toHaveBeenCalledExactlyOnceWith(
    'Recalibrate this robot.',
    'do',
    [robot.id],
    false,
    undefined,
    expect.any(Object)
  )
  // The robot rides as a mention: a name can come from an ingested file.
  expect(JSON.stringify(send.mock.calls[0])).not.toContain('Rover')
  expect(useSolSidebarStore.getState().open).toBe(true)
})

it('says Saved alone when no record says who calibrated, and nothing when no part is calibrated', async () => {
  vi.mocked(hardwareApi.getHardwareConfig).mockResolvedValue({
    entry_id: 'entry',
    robot_entity_id: robot.id,
    config: {
      schema_version: 1,
      robot_entity_id: robot.id,
      parts: {
        imu: {
          lifecycle: 'planned',
          calibration: { owner: 'repo', values: { range_min: 0, range_max: 4095 } }
        }
      }
    }
  })
  const view = render(<Harness />)
  const calibration = await screen.findByRole('region', { name: 'Calibration' })
  expect(within(calibration).getByText('Saved')).toBeInTheDocument()
  vi.mocked(hardwareApi.getHardwareConfig).mockResolvedValue({
    entry_id: 'entry',
    robot_entity_id: robot.id,
    config: {
      schema_version: 1,
      robot_entity_id: robot.id,
      parts: { imu: { lifecycle: 'planned' } }
    }
  })
  view.rerender(<Harness entities={[...ENTITIES]} />)
  await waitFor(() => expect(hardwareApi.getHardwareConfig).toHaveBeenCalledTimes(2))
  await waitFor(() => expect(screen.queryByRole('region', { name: 'Calibration' })).toBeNull())
})

it('hands the robot to the Live Bench handler', async () => {
  render(<Harness bench />)
  const bench = screen.getByRole('region', { name: 'Live Bench' })
  await userEvent.click(within(bench).getByRole('button', { name: 'Show on Live Bench' }))
  expect(showOnBench).toHaveBeenCalledExactlyOnceWith(robot)
})

it('removes the robot from the graph and closes its panel', async () => {
  const mine = { ...robot, properties: { onboarded_by: 'u1' } }
  vi.mocked(hardwareApi.setInGraph).mockResolvedValue({ entity: mine, in_graph: false, updated: 1 })
  render(<Harness entities={[mine, imu, motor]} />)
  const section = screen.getByRole('region', { name: 'In this workspace' })
  expect(
    within(section).getByText('Removing it from the graph keeps it in your hardware connections.')
  ).toBeInTheDocument()
  await userEvent.click(within(section).getByRole('button', { name: 'Remove from graph' }))
  expect(hardwareApi.setInGraph).toHaveBeenCalledExactlyOnceWith('p1', robot.id, false)
  await waitFor(() => expect(changed).toHaveBeenCalledExactlyOnceWith(robot.id))
})

it('sends one removal while it is pending', () => {
  vi.mocked(hardwareApi.setInGraph).mockReturnValue(deferred<never>().promise)
  render(<Harness entities={[{ ...robot, properties: { onboarded_by: 'u1' } }, imu, motor]} />)
  const button = screen.getByRole('button', { name: 'Remove from graph' })
  fireEvent.click(button)
  expect(button).toBeDisabled()
  fireEvent.click(button)
  expect(hardwareApi.setInGraph).toHaveBeenCalledOnce()
  expect(changed).not.toHaveBeenCalled()
})

it('keeps a refused removal visible', async () => {
  const refusal = 'Only the person who onboarded this hardware can take it out of the graph.'
  vi.mocked(hardwareApi.setInGraph).mockRejectedValue(new ApiError(403, 'forbidden', refusal))
  render(<Harness entities={[{ ...robot, properties: { onboarded_by: 'u2' } }, imu, motor]} />)
  await userEvent.click(screen.getByRole('button', { name: 'Remove from graph' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(refusal)
  expect(changed).not.toHaveBeenCalled()
  expect(screen.getByRole('button', { name: 'Remove from graph' })).toBeEnabled()
  expect(screen.getByRole('heading', { name: 'Rover' })).toBeInTheDocument()
})

it.each([
  ['Port busy', 'Connection failed. Port busy'],
  [null, 'Connection failed. Retry from the saved hardware.']
])('shows a failed local connection with its error (%s)', (error, text) => {
  const connection = (status: string): Entity => ({
    ...robot,
    properties: {
      connection: { managed_by: 'local_runtime', attempt_id: 'a', status, session_id: null, error }
    }
  })
  const view = render(<Harness entities={[connection('failed')]} relations={[]} />)
  expect(screen.getByRole('alert')).toHaveTextContent(text)
  // Every other connection word is the status chip's.
  view.rerender(<Harness entities={[connection('connected')]} relations={[]} />)
  expect(screen.queryByRole('alert')).toBeNull()
  expect(screen.getByText('Unknown, streaming')).toHaveAttribute('data-status', 'streaming')
})

it('reads nothing offline and offers no Rename, Delete or removal', async () => {
  useAuthStore.setState({ status: 'unauthenticated', user: null })
  render(<Harness entities={[{ ...robot, properties: { onboarded_by: 'u1' } }, imu, motor]} />)
  await act(async () => {})
  for (const read of READS) expect(read).not.toHaveBeenCalled()
  expect(screen.getByRole('heading', { name: 'Rover' })).toBeInTheDocument()
  expect(screen.getByText('robot · 2 parts')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Rename' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Delete robot…' })).not.toBeInTheDocument()
  expect(screen.queryByRole('region', { name: 'In this workspace' })).toBeNull()
})

it('shows only this robot’s pending suggestions with their verbatim reason; Accept and Reject decide', async () => {
  vi.mocked(hardwareApi.listHardwareSuggestions).mockResolvedValue([
    suggestion({}),
    suggestion({ id: 's-2', subject_ref: 'usb:zzz', candidate_robot_id: 'robot-2' })
  ])
  vi.mocked(hardwareApi.acceptHardwareSuggestion).mockResolvedValue(
    suggestion({ status: 'accepted' })
  )
  vi.mocked(hardwareApi.rejectHardwareSuggestion).mockResolvedValue(
    suggestion({ status: 'rejected' })
  )
  render(<Harness />)
  const row = await screen.findByRole('listitem', { name: 'usb:abc' })
  expect(screen.getByRole('region', { name: 'Pending suggestions' })).toContainElement(row)
  expect(screen.queryByText('usb:zzz')).not.toBeInTheDocument()
  expect(within(row).getByText('Six servos answered on the bus.')).toBeInTheDocument()
  await userEvent.click(within(row).getByRole('button', { name: 'Accept' }))
  expect(hardwareApi.acceptHardwareSuggestion).toHaveBeenCalledExactlyOnceWith('p1', 's-1')
  await waitFor(() => expect(changed).toHaveBeenCalledOnce())
  await userEvent.click(within(row).getByRole('button', { name: 'Reject' }))
  expect(hardwareApi.rejectHardwareSuggestion).toHaveBeenCalledExactlyOnceWith('p1', 's-1')
})

it('keeps a failed decision visible', async () => {
  vi.mocked(hardwareApi.listHardwareSuggestions).mockResolvedValue([suggestion({})])
  vi.mocked(hardwareApi.acceptHardwareSuggestion).mockRejectedValue(new Error('Gone stale'))
  render(<Harness />)
  await userEvent.click(await screen.findByRole('button', { name: 'Accept' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('Gone stale')
  expect(changed).not.toHaveBeenCalled()
})

// SOLUSDEV-326: any of the robot's brains known only by its USB port position earns the note
// (a port-position binding is `port-<location>`; its device ref is `usb:port-<location>`).
it.each([
  ['port-5-1.2.3', 'identity from the USB port — keep it in this port'],
  ['5B42134331', null]
])('notes a brain identified by its USB port (%s)', async (binding, note) => {
  vi.mocked(hardwareApi.getEntityHardwareConfig).mockResolvedValue(
    ownConfig({
      schema_version: 2,
      entity_id: robot.id,
      identity: [
        { kind: 'mcu', binding: { kind: 'usb_serial', binding: 'AAAA' } },
        { kind: 'mcu', binding: { kind: 'usb_serial', binding } }
      ]
    })
  )
  render(<Harness />)
  await waitFor(() =>
    expect(hardwareApi.getEntityHardwareConfig).toHaveBeenCalledExactlyOnceWith('p1', robot.id)
  )
  if (note) expect(await screen.findByText(note)).toBeInTheDocument()
  else expect(screen.queryByText(/keep it in this port/)).toBeNull()
})

it('lists no unassigned parts: lone parts live on the Hardware page (SOLUSDEV-326)', async () => {
  render(<Harness />)
  await act(async () => {})
  expect(screen.queryByText('Unassigned parts')).toBeNull()
  expect(screen.queryByRole('button', { name: /^Attach to/ })).toBeNull()
  expect(Object.keys(import.meta.glob('../robots/RobotOrphans.tsx'))).toEqual([])
})

it('renames from the heading, trims the name, and cancels cleanly', async () => {
  render(<Harness />)
  await userEvent.click(screen.getByRole('button', { name: 'Rename' }))
  const input = screen.getByRole('textbox', { name: 'Robot name' })
  expect(input).toHaveAttribute('maxlength', '512')
  await userEvent.clear(input)
  await userEvent.type(input, '   ')
  expect(screen.getByRole('button', { name: 'Save name' })).toBeDisabled()
  await userEvent.clear(input)
  await userEvent.type(input, '  Scout  ')
  await userEvent.click(screen.getByRole('button', { name: 'Save name' }))
  expect(api.renamePhysicalRobot).toHaveBeenCalledWith('p1', robot, 'Scout', expect.anything())
  expect(changed).toHaveBeenCalledOnce()
  await userEvent.click(screen.getByRole('button', { name: 'Rename' }))
  await userEvent.click(screen.getByRole('button', { name: 'Cancel rename' }))
  expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Rename' }))
  await userEvent.keyboard('{Escape}')
  expect(screen.queryByRole('textbox', { name: 'Robot name' })).not.toBeInTheDocument()
})

it('keeps a failed rename draft, refreshes conflicts, and retries only with a fresh version', async () => {
  vi.mocked(api.renamePhysicalRobot)
    .mockRejectedValueOnce(new ApiError(409, 'conflict', 'Changed'))
    .mockResolvedValue({ ...robot, name: 'Scout', version: 3 })
  const view = render(<Harness />)
  await userEvent.click(screen.getByRole('button', { name: 'Rename' }))
  const input = screen.getByRole('textbox', { name: 'Robot name' })
  await userEvent.clear(input)
  await userEvent.type(input, 'Scout')
  await userEvent.click(screen.getByRole('button', { name: 'Save name' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(/changed.*review/i)
  expect(input).toHaveValue('Scout')
  expect(screen.getByRole('button', { name: 'Save name' })).toBeDisabled()
  expect(changed).toHaveBeenCalledOnce()
  const refreshed = { ...robot, name: 'Updated by teammate', version: 2 }
  view.rerender(<Harness entities={[refreshed, imu, motor]} />)
  expect(screen.getByRole('textbox', { name: 'Robot name' })).toHaveValue('Scout')
  expect(screen.getByText('Current name: Updated by teammate')).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Save name' }))
  expect(api.renamePhysicalRobot).toHaveBeenLastCalledWith(
    'p1',
    refreshed,
    'Scout',
    expect.anything()
  )
})

it('deletes in two steps: the concrete line, Keep cancels, Delete robot removes', async () => {
  render(<Harness />)
  expect(screen.queryByText(/other links are retained/)).not.toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Delete robot…' }))
  expect(
    screen.getByText('Delete Rover? Its parts and other links are retained.')
  ).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Keep' }))
  expect(api.deletePhysicalRobot).not.toHaveBeenCalled()
  expect(screen.queryByText(/other links are retained/)).not.toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Delete robot…' }))
  await userEvent.click(screen.getByRole('button', { name: 'Delete robot' }))
  expect(api.deletePhysicalRobot).toHaveBeenCalledWith('p1', robot, expect.anything())
  await waitFor(() => expect(changed).toHaveBeenCalledWith(robot.id))
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

it('blocks duplicate confirmation writes while deletion is pending', async () => {
  const pending = deferred<{ deleted_entity_id: string; retained_part_ids: string[] }>()
  vi.mocked(api.deletePhysicalRobot).mockReturnValue(pending.promise)
  render(<Harness />)
  await userEvent.click(screen.getByRole('button', { name: 'Delete robot…' }))
  const confirm = screen.getByRole('button', { name: 'Delete robot' })
  fireEvent.click(confirm)
  fireEvent.click(confirm)
  expect(api.deletePhysicalRobot).toHaveBeenCalledOnce()
  await act(async () => {
    pending.resolve({ deleted_entity_id: robot.id, retained_part_ids: [] })
  })
  expect(changed).toHaveBeenCalledOnce()
})

it('keeps a deletion failure visible without claiming parts were unassigned', async () => {
  vi.mocked(api.deletePhysicalRobot).mockRejectedValue(
    new ApiError(403, 'forbidden', 'Member access required')
  )
  render(<Harness />)
  await userEvent.click(screen.getByRole('button', { name: 'Delete robot…' }))
  await userEvent.click(screen.getByRole('button', { name: 'Delete robot' }))
  expect(await screen.findByText(/Member access required/)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Delete robot' })).toBeInTheDocument()
  expect(changed).not.toHaveBeenCalled()
})

it('still shows a legacy category row’s parts and the Guide/Expert line', () => {
  render(
    <Harness
      entities={[robot, sensors, imu, motor]}
      relations={[contains(robot, sensors), contains(sensors, imu), contains(robot, motor)]}
      selected={sensors.id}
    />
  )
  expect(screen.getByRole('heading', { name: 'Sensors' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Reveal Wrist IMU' })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Reveal Drive motor' })).not.toBeInTheDocument()
  expect(screen.getByText('Parts assigned to this category appear inside.')).toBeInTheDocument()
  act(() => useSettingsStore.setState({ solMode: 'Expert' }))
  expect(screen.getByText('Assigned parts inside.')).toBeInTheDocument()
  for (const read of READS) expect(read).not.toHaveBeenCalled()
})

it('reads once per robot and again only after the snapshot changes', async () => {
  const view = render(<Harness />)
  await waitFor(() => expect(topologyApi.readHardwareTopology).toHaveBeenCalledOnce())
  view.rerender(<Harness selected={sensors.id} />)
  view.rerender(<Harness />)
  await act(async () => {})
  for (const read of READS) expect(read).toHaveBeenCalledOnce()
  view.rerender(<Harness entities={[...ENTITIES]} />)
  await waitFor(() => {
    for (const read of READS) expect(read).toHaveBeenCalledTimes(2)
  })
  // The status is the Hardware page's derivation, never a bench session.
  expect(resources.listBenchSessions).not.toHaveBeenCalled()
})
