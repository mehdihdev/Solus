// SOLUSDEV-330 P2-16: the add menu (live-bench.md §7). It starts nothing itself: `onAdd`,
// `onOpenRun` and `onOnboard` belong to the screen.
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { useRef, useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import { takeSimulationNodeRequest } from '../../graph/simulationAnchor'
import type { BenchItem, PartView, PartViewStatus } from '../benchScreen.types'
import type { RunSummary } from '../runs/runsApi'
import { getCadNodes } from '../twin/twinApi'
import type { CadNodeRow, CadNodes } from '../twin/twin.types'
import { BenchAddMenu, type BenchAddMenuProps } from './BenchAddMenu'

// The CAD rows' read: no test reaches the network.
vi.mock('../twin/twinApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../twin/twinApi')>()),
  getCadNodes: vi.fn(async () => ({ nodes: [], more: false }))
}))
const cadRead = vi.mocked(getCadNodes)

const NOW = Date.parse('2026-11-18T12:00:00Z')
const on: PartViewStatus = { kind: 'connected', at: null, session_id: 's1' }
const off: PartViewStatus = { kind: 'not_connected', at: null, session_id: null }

const view = (id: string, extra: Partial<PartView> = {}): PartView => ({
  entity_id: id,
  name: id,
  model: null,
  root_id: 'rover',
  robot_id: 'rover',
  robot_name: 'Rover',
  robot_in_graph: true,
  in_graph: true,
  plain: false,
  device_keys: [],
  channels: [],
  limits: [],
  bands: [],
  status: on,
  subassembly: null,
  cad_node_id: null,
  truncated: false,
  ...extra
})

const lone = (id: string, extra: Partial<PartView> = {}): PartView =>
  view(id, { root_id: id, robot_id: null, robot_name: null, robot_in_graph: null, ...extra })

const run: RunSummary = {
  id: 'run-1',
  robot_id: null,
  session_id: null,
  name: 'Baseline',
  origin: 'live',
  status: 'completed',
  started_at: new Date(NOW - 3_600_000).toISOString(),
  ended_at: new Date(NOW - 3_000_000).toISOString(),
  packet_count: 1,
  drop_count: 0,
  artifact_id: null
}

type Handlers = Pick<BenchAddMenuProps, 'onAdd' | 'onOpenRun' | 'onOnboard' | 'onClose'>

function handlers(): Handlers {
  return { onAdd: vi.fn(), onOpenRun: vi.fn(), onOnboard: vi.fn(), onClose: vi.fn() }
}

interface HarnessProps extends Partial<BenchAddMenuProps> {
  on: Handlers
}

/** The screen's part: the opener under which the menu anchors, the grid it dims. */
function Harness({ on: h, ...rest }: HarnessProps): React.JSX.Element {
  const opener = useRef<HTMLButtonElement>(null)
  const [open, setOpen] = useState(false)
  return (
    <div>
      <button ref={opener} type="button" onClick={() => setOpen(true)}>
        + Add
      </button>
      <div data-testid="grid">grid</div>
      {open && (
        <BenchAddMenu
          views={[]}
          items={[]}
          runs={[]}
          now={NOW}
          openerRef={opener}
          {...h}
          {...rest}
          onClose={() => {
            h.onClose()
            setOpen(false)
          }}
        />
      )}
    </div>
  )
}

function openMenu(props: Partial<BenchAddMenuProps> = {}, h: Handlers = handlers()): Handlers {
  render(<Harness on={h} {...props} />)
  const opener = screen.getByRole('button', { name: '+ Add' })
  opener.focus()
  fireEvent.click(opener)
  return h
}

const dialog = (): HTMLElement => screen.getByRole('dialog', { name: 'Add to the bench' })
const rowOf = (name: string): HTMLElement => {
  const row = screen.getByText(name).closest('li')
  if (!row) throw new Error(`no row for ${name}`)
  return row
}

describe('BenchAddMenu', () => {
  it('is a dialog named Add to the bench with the search field focused', () => {
    openMenu()
    expect(dialog()).toBeInTheDocument()
    const search = screen.getByRole('searchbox', { name: 'Search parts, nodes and sessions' })
    expect(search).toHaveFocus()
    expect(search).toHaveAttribute('placeholder', 'Search parts, nodes and sessions')
  })

  it('closes on Escape and returns the focus to the opener', () => {
    const h = openMenu()
    fireEvent.keyDown(dialog(), { key: 'Escape' })
    expect(h.onClose).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByRole('button', { name: '+ Add' })).toHaveFocus()
  })

  it('still closes on Escape after an Add moves the focus off the panel', () => {
    const h = handlers()
    function Adding(): React.JSX.Element {
      const [items, setItems] = useState<BenchItem[]>([])
      const onAdd: Handlers['onAdd'] = (item) => {
        h.onAdd(item)
        setItems((was) => [...was, { id: item.id, kind: item.kind, via: 'menu', added_at: 1 }])
      }
      return <Harness on={{ ...h, onAdd }} views={[lone('imu')]} items={items} />
    }
    render(<Adding />)
    const opener = screen.getByRole('button', { name: '+ Add' })
    opener.focus()
    fireEvent.click(opener)
    const add = within(rowOf('imu')).getByRole('button', { name: 'Add' })
    add.focus()
    fireEvent.click(add)
    expect(rowOf('imu')).toHaveTextContent('On the bench')
    expect(dialog()).not.toContainElement(document.activeElement as HTMLElement)
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(h.onClose).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByRole('button', { name: '+ Add' })).toHaveFocus()
  })

  it('closes once on an Escape pressed inside the panel', () => {
    const h = openMenu()
    fireEvent.keyDown(screen.getByRole('searchbox'), { key: 'Escape' })
    expect(h.onClose).toHaveBeenCalledTimes(1)
  })

  it('closes on an outside click and returns the focus, but not on a click inside', () => {
    const h = openMenu()
    fireEvent.mouseDown(screen.getByRole('searchbox'))
    expect(h.onClose).not.toHaveBeenCalled()
    fireEvent.mouseDown(screen.getByTestId('grid'))
    expect(h.onClose).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('button', { name: '+ Add' })).toHaveFocus()
  })

  it('covers the grid with a scrim while open', () => {
    const h = openMenu()
    const scrim = document.querySelector('.bench-add-menu__scrim')
    expect(scrim).not.toBeNull()
    expect(scrim).toHaveAttribute('aria-hidden', 'true')
    fireEvent.mouseDown(scrim as Element)
    expect(h.onClose).toHaveBeenCalledTimes(1)
    expect(document.querySelector('.bench-add-menu__scrim')).toBeNull()
  })

  it('keeps group headings in sentence case', () => {
    openMenu({ views: [view('elbow')] })
    const heading = screen.getByRole('heading', { name: 'Hardware in the workspace graph' })
    expect(heading.textContent).toBe('Hardware in the workspace graph')
    expect(screen.getByRole('heading', { name: 'From the workspace' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Recordings' })).toBeInTheDocument()
    expect(
      screen.queryByRole('heading', { name: 'Hardware connections not in the graph' })
    ).toBeNull()
  })
})

describe('BenchAddMenu rows', () => {
  it('gives a not-connected row its status words and no button', () => {
    openMenu({ views: [lone('motor_driver board', { status: off })] })
    const row = rowOf('motor_driver board')
    expect(row).toHaveTextContent('motor_driver board · not connected')
    expect(within(row).queryByRole('button')).toBeNull()
  })

  it('calls onAdd with the item when Add is pressed', () => {
    const h = openMenu({ views: [lone('imu')] })
    fireEvent.click(within(rowOf('imu')).getByRole('button', { name: 'Add' }))
    expect(h.onAdd).toHaveBeenCalledWith({ id: 'imu', kind: 'part' })
  })

  it('marks what is on the bench with no button', () => {
    const items: BenchItem[] = [{ id: 'imu', kind: 'part', via: 'menu', added_at: 1 }]
    openMenu({ views: [lone('imu')], items })
    const row = rowOf('imu')
    expect(row).toHaveTextContent('On the bench')
    expect(within(row).queryByRole('button', { name: 'Add' })).toBeNull()
  })

  it('opens the single parts in place, focuses the first and offers to hide them', () => {
    const h = openMenu({ views: [view('elbow'), view('wrist', { status: off })] })
    const toggle = screen.getByRole('button', { name: 'Pick single parts: elbow and wrist' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(toggle).toHaveTextContent('Hide single parts')
    const elbow = rowOf('elbow')
    expect(elbow.contains(document.activeElement)).toBe(true)
    expect(rowOf('wrist')).toHaveTextContent('wrist · not connected')
    fireEvent.click(within(elbow).getByRole('button', { name: 'Add' }))
    expect(h.onAdd).toHaveBeenCalledWith({ id: 'rover', kind: 'robot', part_ids: ['elbow'] })
    fireEvent.click(toggle)
    expect(screen.queryByText('elbow')).toBeNull()
  })

  it('opens a past session with Open', () => {
    const h = openMenu({ runs: [run] })
    const row = rowOf('Baseline · 10 min · today')
    fireEvent.click(within(row).getByRole('button', { name: 'Open' }))
    expect(h.onOpenRun).toHaveBeenCalledWith(run)
  })

  it('ends with Onboard new hardware', () => {
    const h = openMenu({ runs: [run] })
    const buttons = within(dialog()).getAllByRole('button')
    const last = buttons[buttons.length - 1]
    expect(last).toHaveTextContent('Onboard new hardware')
    fireEvent.click(last)
    expect(h.onOnboard).toHaveBeenCalledTimes(1)
  })

  it('filters by the search text', () => {
    openMenu({ views: [lone('imu'), lone('load cell')] })
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'load' } })
    expect(screen.getByText('load cell')).toBeInTheDocument()
    expect(screen.queryByText('imu')).toBeNull()
  })

  it('says when the recordings could not be read', () => {
    openMenu({ runsFailed: true })
    expect(screen.getByText('Sessions could not be loaded.')).toBeInTheDocument()
  })

  it('renders every name as text', () => {
    openMenu({ views: [lone('<img src=x onerror=alert(1)>')] })
    expect(screen.getByText('<img src=x onerror=alert(1)>')).toBeInTheDocument()
    expect(document.querySelector('img')).toBeNull()
  })
})

// SOLUSDEV-330 P6-22 (live-bench.md §7): the file row is an action row; the screen holds the
// file input, so its Open hands over and the menu closes.
describe('BenchAddMenu: the file row', () => {
  it('opens a recording file with the file row’s Open, which closes the menu', () => {
    const onOpenFile = vi.fn()
    const h = openMenu({ runs: [run], onOpenFile })
    const row = rowOf('MCAP file or ROS bag')
    expect(row).toHaveTextContent('Open a recording from a file. A recording never creates a part.')
    // Its own name, so it is never taken for a past session's Open.
    const open = within(row).getByRole('button', { name: 'Open MCAP file or ROS bag' })
    expect(open).toHaveTextContent(/^Open$/)
    fireEvent.click(open)
    expect(onOpenFile).toHaveBeenCalledTimes(1)
    expect(h.onOpenRun).not.toHaveBeenCalled()
    expect(h.onClose).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('dialog')).toBeNull()
  })
})

// SOLUSDEV-330 P9-17 (live-bench.md §7): the Simulation row only opens the Workspace's Simulation
// node. It lists no scene and no test and has no Run of its own.
describe('BenchAddMenu: the Simulation row', () => {
  it('requests the Simulation node, goes to the Workspace and closes the menu', () => {
    takeSimulationNodeRequest()
    let askedBeforeGoing = false
    const onOpenSimulation = vi.fn(() => {
      // The request is made before the screen changes: the next Workspace mount reads it once.
      askedBeforeGoing = takeSimulationNodeRequest()
    })
    const h = openMenu({ onOpenSimulation })
    const row = rowOf('Simulation scenes and tests')
    expect(row).toHaveTextContent('They are added from the Simulation node.')
    expect(row).not.toHaveTextContent('coming in a later update')
    const open = within(row).getByRole('button', { name: 'Open Simulation scenes and tests' })
    expect(open).toHaveTextContent(/^Open$/)
    fireEvent.click(open)
    expect(onOpenSimulation).toHaveBeenCalledTimes(1)
    expect(h.onClose).toHaveBeenCalledTimes(1)
    expect(h.onAdd).not.toHaveBeenCalled()
    expect(h.onOpenRun).not.toHaveBeenCalled()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(askedBeforeGoing).toBe(true)
  })

  it('still asks for the node and closes when the screen gives no navigation', () => {
    takeSimulationNodeRequest()
    const h = openMenu({ runs: [run] })
    fireEvent.click(screen.getByRole('button', { name: 'Open Simulation scenes and tests' }))
    expect(h.onClose).toHaveBeenCalledTimes(1)
    expect(takeSimulationNodeRequest()).toBe(true)
  })

  it('keeps the Simulation Open apart from the file row and a past session’s Open', () => {
    const h = openMenu({ runs: [run], onOpenFile: vi.fn() })
    expect(screen.getAllByRole('button', { name: 'Open' })).toHaveLength(1)
    expect(screen.getByRole('button', { name: 'Open MCAP file or ROS bag' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Open Simulation scenes and tests' })).toBeVisible()
    expect(h.onClose).not.toHaveBeenCalled()
  })

  it('matches the menu search, and shows the row alone for its own words', () => {
    openMenu()
    const search = screen.getByRole('searchbox', { name: 'Search parts, nodes and sessions' })
    fireEvent.change(search, { target: { value: 'scenes and tests' } })
    expect(screen.getByText('Simulation scenes and tests')).toBeInTheDocument()
    expect(screen.queryByText('Scene model (URDF or MJCF)')).toBeNull()
    fireEvent.change(search, { target: { value: 'zzz-nothing' } })
    expect(screen.queryByText('Simulation scenes and tests')).toBeNull()
  })
})

// SOLUSDEV-330 P8-16 (live-bench.md §7): the CAD rows come from `GET /bench/cad-nodes` of the open
// project; Add hands a `cad` item to the screen, whose add (`via: 'menu'`) closes the menu.
describe('BenchAddMenu: the CAD rows', () => {
  const arm: CadNodeRow = { id: 'cad-arm', name: 'Arm assembly', kind: 'assembly', sourceName: 'w' }
  const answer = (nodes: CadNodeRow[]): CadNodes => ({ nodes, more: false })

  beforeEach(() => {
    cadRead.mockReset()
    cadRead.mockResolvedValue(answer([arm]))
    useWorkspaceStore.setState({ project: { id: 'p1', name: 'Rover' } })
  })
  afterEach(() => useWorkspaceStore.setState({ project: null }))

  it('lists the read rows under From the workspace with Add, which hands over a cad item', async () => {
    const h = openMenu()
    const row = (await screen.findByText('Arm assembly')).closest('li') as HTMLElement
    expect(row).toHaveTextContent('Arm assembly · assembly')
    const section = screen.getByRole('region', { name: 'From the workspace' })
    expect(section).toContainElement(row)
    fireEvent.click(within(row).getByRole('button', { name: 'Add' }))
    expect(h.onAdd).toHaveBeenCalledWith({ id: 'cad-arm', kind: 'cad' })
    // No `via`: the screen's add takes its default, the menu's.
    expect(vi.mocked(h.onAdd).mock.calls[0]).toHaveLength(1)
    expect(cadRead).toHaveBeenCalledWith('p1', '')
  })

  it('reads On the bench with no button for a node already on the bench', async () => {
    const items: BenchItem[] = [{ id: 'cad-arm', kind: 'cad', via: 'show', added_at: 1 }]
    openMenu({ items })
    const row = (await screen.findByText('Arm assembly')).closest('li') as HTMLElement
    expect(row).toHaveTextContent('On the bench')
    expect(within(row).queryByRole('button')).toBeNull()
  })

  it('searches through the read: the typed words go to the server as its q', async () => {
    cadRead.mockImplementation(async (_project: string, q: string) =>
      answer(q === 'grip' ? [{ ...arm, id: 'cad-grip', name: 'gripper', kind: 'part' }] : [arm])
    )
    openMenu()
    await screen.findByText('Arm assembly')
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'grip' } })
    expect(await screen.findByText('gripper')).toBeInTheDocument()
    expect(screen.queryByText('Arm assembly')).toBeNull()
    expect(rowOf('gripper')).toHaveTextContent('gripper · part')
    expect(cadRead).toHaveBeenLastCalledWith('p1', 'grip')
  })

  it('draws no CAD row when the read has none, or fails, and reads nothing with no project', async () => {
    cadRead.mockResolvedValue(answer([]))
    openMenu()
    await waitFor(() => expect(cadRead).toHaveBeenCalledTimes(1))
    expect(rowOf('Simulation scenes and tests')).toBeInTheDocument()
    const section = screen.getByRole('region', { name: 'From the workspace' })
    expect(within(section).getAllByRole('listitem')).toHaveLength(1)
    cleanup()
    cadRead.mockReset()
    useWorkspaceStore.setState({ project: null })
    openMenu()
    expect(cadRead).not.toHaveBeenCalled()
  })

  it('renders a node name as text', async () => {
    cadRead.mockResolvedValue(answer([{ ...arm, name: '<img src=x onerror=alert(1)>' }]))
    openMenu()
    expect(await screen.findByText('<img src=x onerror=alert(1)>')).toBeInTheDocument()
    expect(document.querySelector('img')).toBeNull()
  })
})

// SOLUSDEV-330 P5-14 (live-bench.md §7, W7): the screen tells the menu whether this computer
// lists a video input; without that the camera row could never be added from the menu.
describe('BenchAddMenu: a camera part', () => {
  const video = [
    {
      name: 'frame',
      unit: null,
      display: 'video',
      range: null,
      role: null,
      declared: true,
      live: true
    }
  ] as PartView['channels']
  const cam = lone('bench_cam', { channels: video, status: off })

  it('reads a camera is on this computer with Add when the screen says one is', () => {
    const h = openMenu({ views: [cam], cameraHere: true })
    const row = rowOf('bench_cam')
    expect(row).toHaveTextContent('bench_cam · a camera is on this computer')
    fireEvent.click(within(row).getByRole('button', { name: 'Add' }))
    expect(h.onAdd).toHaveBeenCalledWith({ id: 'bench_cam', kind: 'part' })
  })

  it('reads no camera on this computer with no button when none is listed', () => {
    openMenu({ views: [cam] })
    const row = rowOf('bench_cam')
    expect(row).toHaveTextContent('bench_cam · no camera on this computer')
    expect(within(row).queryByRole('button')).toBeNull()
  })
})
