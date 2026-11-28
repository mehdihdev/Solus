// SOLUSDEV-330 P2-18: the header's picker (live-bench.md §3, §4): its label, the list of what is on
// the bench with each row's ring and word, choosing, taking off, the keyboard.
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import type { BenchItem, PartView, PartViewStatus } from '../benchScreen.types'
import { useBenchFindingFocusStore } from '../findings/benchFindingFocusStore'
import { benchLabel, benchParts } from '../layout/benchBoardModel'
import { TWIN_COPY } from '../twin/twinCopy.constants'
import { BenchPicker, type BenchPickerProps } from './BenchPicker'

const ROVER = 'rover'
const connected: PartViewStatus = { kind: 'connected', at: null, session_id: 's1' }
const notConnected: PartViewStatus = { kind: 'not_connected', at: null, session_id: null }

const view = (id: string, extra: Partial<PartView> = {}): PartView => ({
  entity_id: id,
  name: id,
  model: null,
  root_id: ROVER,
  robot_id: ROVER,
  robot_name: 'Rover',
  robot_in_graph: true,
  in_graph: true,
  plain: false,
  device_keys: [],
  channels: [],
  limits: [],
  bands: [],
  status: connected,
  subassembly: null,
  cad_node_id: null,
  truncated: false,
  ...extra
})

const lone = (id: string, extra: Partial<PartView> = {}): PartView =>
  view(id, { root_id: id, robot_id: null, robot_name: null, robot_in_graph: null, ...extra })

const item = (id: string, kind: BenchItem['kind'], addedAt = 1, partIds?: string[]): BenchItem =>
  partIds
    ? { id, kind, part_ids: partIds, via: 'menu', added_at: addedAt }
    : { id, kind, via: 'menu', added_at: addedAt }

function props(
  items: BenchItem[],
  views: PartView[],
  extra: Partial<BenchPickerProps> = {},
  sessions: BenchSession[] = []
): BenchPickerProps {
  return {
    items,
    views,
    parts: benchParts({ items }, views, sessions).parts,
    sessions,
    findingsByPart: new Map(),
    onChoose: vi.fn(),
    onTakeOff: vi.fn(),
    onTakeOffPart: vi.fn(),
    ...extra
  }
}

function openList(label: string): HTMLElement {
  fireEvent.click(screen.getByRole('button', { name: label }))
  return screen.getByRole('dialog', { name: label })
}

const rows = (list: HTMLElement): HTMLElement[] =>
  within(list)
    .getAllByRole('listitem')
    .filter((row) => row.parentElement?.closest('li') === null)

const roverParts = [
  view('shoulder'),
  view('elbow'),
  view('wrist'),
  view('gripper'),
  view('base'),
  view('lidar_mount', { status: notConnected })
]

beforeEach(() => {
  act(() => useBenchFindingFocusStore.getState().resetScope())
})

describe('BenchPicker', () => {
  it('labels itself from benchLabel', () => {
    const items = [item('elbow', 'part', 1), item('imu', 'part', 2)]
    const views = [lone('elbow'), lone('imu')]
    render(<BenchPicker {...props(items, views)} />)
    const label = benchLabel({ items }, views)
    expect(label).toBe('elbow and imu')
    const trigger = screen.getByRole('button', { name: label })
    expect(trigger).toHaveAttribute('aria-expanded', 'false')
  })

  it('lists a row per item with its status ring and word', () => {
    const items = [item('elbow', 'part', 1), item('imu', 'part', 2)]
    const views = [lone('elbow'), lone('imu', { status: notConnected })]
    render(<BenchPicker {...props(items, views)} />)
    const list = openList('elbow and imu')
    const [first, second] = rows(list)
    expect(rows(list)).toHaveLength(2)
    expect(first).toHaveTextContent('elbow')
    expect(first).toHaveTextContent('Connected')
    expect(first.querySelector('[data-status="connected"]')).not.toBeNull()
    expect(second).toHaveTextContent('Not connected')
    expect(second.querySelector('[data-status="not_connected"]')).not.toBeNull()
  })

  it('reads 5 of 6 connected for a robot with mixed parts and opens to its parts', () => {
    const items = [item(ROVER, 'robot', 1)]
    render(<BenchPicker {...props(items, roverParts)} />)
    const list = openList('Rover')
    const [row] = rows(list)
    expect(row.querySelector('[data-status="not_connected"]')).not.toBeNull()
    const toggle = within(row).getByRole('button', { name: '5 of 6 connected' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    const parts = within(row).getAllByRole('listitem')
    expect(parts).toHaveLength(6)
    expect(parts[1]).toHaveTextContent('elbow')
    expect(parts[1]).toHaveTextContent('Connected')
    // The parts by name in natural order (entry 237): base, elbow, gripper, lidar_mount, …
    expect(parts[3]).toHaveTextContent('lidar_mount')
    expect(parts[3]).toHaveTextContent('Not connected')
  })

  it('reads a plain connection as Unknown, streaming', () => {
    const plain = lone('usb-board', {
      plain: true,
      robot_id: 'usb-board',
      robot_name: 'USB adapter',
      status: { kind: 'streaming', at: null, session_id: 's1' }
    })
    render(<BenchPicker {...props([item('usb-board', 'robot', 1)], [plain])} />)
    const [row] = rows(openList('USB adapter'))
    expect(row).toHaveTextContent('USB adapter')
    expect(row).toHaveTextContent('Unknown, streaming')
  })
})

describe('BenchPicker row lines and tags', () => {
  it("shows the tags of its part's findings on a row", () => {
    act(() =>
      useBenchFindingFocusStore.getState().setFindings([
        { id: 'f-a', at: 1 },
        { id: 'f-b', at: 2 }
      ])
    )
    const onJump = vi.fn()
    const items = [item('elbow', 'part', 1), item('imu', 'part', 2)]
    const findingsByPart = new Map([['elbow', [{ id: 'f-b' }]]])
    render(
      <BenchPicker {...props(items, [lone('elbow'), lone('imu')], { findingsByPart, onJump })} />
    )
    const [elbow, imu] = rows(openList('elbow and imu'))
    const tag = within(elbow).getByRole('button', { name: 'Finding F2' })
    expect(within(imu).queryByRole('button', { name: /^Finding / })).toBeNull()
    fireEvent.click(tag)
    expect(onJump).toHaveBeenCalledWith('f-b')
  })
})

describe('BenchPicker actions', () => {
  it('calls onChoose with the part ids of the chosen row and closes', () => {
    const items = [item(ROVER, 'robot', 1, ['elbow', 'wrist'])]
    const p = props(items, roverParts)
    render(<BenchPicker {...p} />)
    const list = openList('elbow and wrist')
    fireEvent.click(within(rows(list)[0]).getByRole('button', { name: 'Rover' }))
    expect(p.onChoose).toHaveBeenCalledWith(['elbow', 'wrist'])
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('takes off an item, or one part of a robot from its opened row', () => {
    const items = [item(ROVER, 'robot', 1)]
    const p = props(items, roverParts)
    render(<BenchPicker {...p} />)
    const [row] = rows(openList('Rover'))
    const offs = within(row).getAllByRole('button', { name: 'Take off the bench' })
    fireEvent.click(offs[0])
    expect(p.onTakeOff).toHaveBeenCalledWith(items[0])
    fireEvent.click(within(row).getByRole('button', { name: '5 of 6 connected' }))
    const elbow = within(row).getAllByRole('listitem')[1]
    fireEvent.click(within(elbow).getByRole('button', { name: 'Take off the bench' }))
    expect(p.onTakeOffPart).toHaveBeenCalledWith('elbow')
  })

  it('keeps a part that stopped listed as Not connected', () => {
    const items = [item('elbow', 'part', 1)]
    const { rerender } = render(<BenchPicker {...props(items, [lone('elbow')])} />)
    const list = openList('elbow')
    expect(rows(list)[0]).toHaveTextContent('Connected')
    rerender(<BenchPicker {...props(items, [lone('elbow', { status: notConnected })])} />)
    const after = screen.getByRole('dialog', { name: 'elbow' })
    expect(rows(after)).toHaveLength(1)
    expect(rows(after)[0]).toHaveTextContent('Not connected')
  })
})

describe('BenchPicker: a part whose data stopped (live-bench.md §6 "Greyed window")', () => {
  it('reads Not connected with the hollow ring while its connection still says connected', () => {
    const items = [item('elbow', 'part', 1)]
    const views = [lone('elbow')]
    const stopped = { stalePartIds: new Set(['elbow']) }
    const { rerender } = render(<BenchPicker {...props(items, views, stopped)} />)
    const [row] = rows(openList('elbow'))
    expect(row).toHaveTextContent('Not connected')
    expect(row.querySelector('.bench-picker__ring')).toHaveAttribute('data-status', 'not_connected')

    // A connection that never sent data is no part of that set: it reads as its connection says.
    rerender(<BenchPicker {...props(items, views, { stalePartIds: new Set() })} />)
    const [again] = rows(screen.getByRole('dialog', { name: 'elbow' }))
    expect(again).toHaveTextContent('Connected')
    expect(again).not.toHaveTextContent('Not connected')
    expect(again.querySelector('.bench-picker__ring')).toHaveAttribute('data-status', 'connected')
  })

  it('counts it out of a robot’s connected parts, and its own row says so', () => {
    const items = [item(ROVER, 'robot', 1)]
    const views = roverParts.map((part) => ({ ...part, status: connected }))
    const stopped = { stalePartIds: new Set(['wrist']) }
    render(<BenchPicker {...props(items, views, stopped)} />)
    const [row] = rows(openList('Rover'))
    expect(row.querySelector('.bench-picker__ring')).toHaveAttribute('data-status', 'not_connected')
    fireEvent.click(within(row).getByRole('button', { name: '5 of 6 connected' }))
    const parts = within(row).getAllByRole('listitem')
    expect(parts.map((part) => part.textContent)).toEqual([
      expect.stringMatching(/^baseConnected/),
      expect.stringMatching(/^elbowConnected/),
      expect.stringMatching(/^gripperConnected/),
      expect.stringMatching(/^lidar_mountConnected/),
      expect.stringMatching(/^shoulderConnected/),
      expect.stringMatching(/^wristNot connected/)
    ])
  })

  it('never turns a part that is not connected into anything else', () => {
    const items = [item('elbow', 'part', 1)]
    const views = [lone('elbow', { status: { kind: 'identifying', at: null, session_id: 's1' } })]
    render(<BenchPicker {...props(items, views, { stalePartIds: new Set(['elbow']) })} />)
    const [row] = rows(openList('elbow'))
    expect(row.querySelector('.bench-picker__ring')).toHaveAttribute('data-status', 'identifying')
  })
})

describe('BenchPicker: its look (the design: bordered, 12 px, weight 600)', () => {
  const css = fs.readFileSync(
    path.join(path.dirname(fileURLToPath(import.meta.url)), 'benchHeader.css'),
    'utf8'
  )
  const rule = (selector: string): string => {
    const at = css.indexOf(`\n${selector} {`)
    return at < 0 ? '' : css.slice(at, css.indexOf('}', at))
  }

  it('draws the trigger with a hairline border at rest and 600 12px text', () => {
    const trigger = rule('.bench-picker__trigger')
    expect(trigger).toContain('border: 1px solid var(--bd);')
    expect(trigger).toMatch(/font: 600 12px\//)
    expect(trigger).not.toContain('transparent')
  })
})

describe('BenchPicker items that reach no part', () => {
  it('reads No longer available for an item with no view', () => {
    const items = [item('elbow', 'part', 1), item('gone-part', 'part', 2)]
    const p = props(items, [lone('elbow')])
    render(<BenchPicker {...p} />)
    const [, gone] = rows(openList('elbow'))
    expect(gone).toHaveTextContent('No longer available')
    fireEvent.click(within(gone).getByRole('button', { name: 'Take off the bench' }))
    expect(p.onTakeOff).toHaveBeenCalledWith(items[1])
  })

  it('names a live session item that reaches no part, and reads a lost session as gone', () => {
    const live: BenchSession = {
      id: 'sess-1',
      mode: 'real',
      provider: 'serial',
      status: 'active',
      link: 'streaming',
      label: 'serial session',
      created_at: '2026-11-18T10:00:00Z',
      ended_at: null,
      device: null,
      device_ids: [],
      counts: { ingested: 0, unresolved: 0 },
      last_summary: null,
      subject: { kind: 'device', root_id: null, name: 'USB adapter', part_ids: [] },
      part_ids: [],
      mine: true,
      started_via: 'sol'
    }
    const items: BenchItem[] = [
      { id: 'sess-1', kind: 'session', via: 'sol', added_at: 1 },
      { id: 'sess-lost', kind: 'session', via: 'sol', added_at: 2 }
    ]
    render(<BenchPicker {...props(items, [], {}, [live])} />)
    const [row, lost] = rows(openList('USB adapter'))
    expect(row).toHaveTextContent('USB adapter')
    expect(row).not.toHaveTextContent('No longer available')
    expect(lost).toHaveTextContent('No longer available')
  })

  it('names its trigger No longer available once every item is gone', () => {
    const items = [item('gone-part', 'part', 1)]
    render(<BenchPicker {...props(items, [])} />)
    const list = openList('No longer available')
    expect(rows(list)[0]).toHaveTextContent('No longer available')
  })
})

describe('BenchPicker: a cad row (SOLUSDEV-330 P8-13)', () => {
  const items = [item('elbow', 'part', 1), item('arm-node', 'cad', 2)]

  it('lists a cad row named by cadNames, with no status word', () => {
    const cadNames = new Map([['arm-node', 'Arm assembly']])
    render(<BenchPicker {...props(items, [lone('elbow')], { cadNames })} />)
    const [, cad] = rows(openList('elbow and Arm assembly'))

    expect(cad).toHaveTextContent(/^Arm assemblyTake off the bench$/)
    expect(cad.querySelector('.bench-picker__ring')).toBeNull()
  })

  it('reads the twin meta word until the twin read names it', () => {
    render(<BenchPicker {...props(items, [lone('elbow')])} />)
    const [, cad] = rows(openList(`elbow and ${TWIN_COPY.metaUnknown}`))

    expect(cad).toHaveTextContent(TWIN_COPY.metaUnknown)
    expect(cad).not.toHaveTextContent('No longer available')
  })

  it('names the CAD node as React text', () => {
    const cadNames = new Map([['arm-node', '<img src=x onerror=alert(1)>']])
    render(<BenchPicker {...props([items[1]], [], { cadNames })} />)
    const [cad] = rows(openList('<img src=x onerror=alert(1)>'))

    expect(cad.querySelector('img')).toBeNull()
  })

  it('takes off only the cad item', () => {
    const p = props(items, [lone('elbow')], { cadNames: new Map([['arm-node', 'Arm']]) })
    render(<BenchPicker {...p} />)
    const [, cad] = rows(openList('elbow and Arm'))
    fireEvent.click(within(cad).getByRole('button', { name: 'Take off the bench' }))

    expect(p.onTakeOff).toHaveBeenCalledTimes(1)
    expect(p.onTakeOff).toHaveBeenCalledWith(items[1])
    expect(p.onTakeOffPart).not.toHaveBeenCalled()
  })

  it('makes a cad row a button that chooses no part (the screen lands on the twin)', () => {
    const p = props(items, [lone('elbow')], { cadNames: new Map([['arm-node', 'Arm assembly']]) })
    render(<BenchPicker {...p} />)
    const [, cad] = rows(openList('elbow and Arm assembly'))
    fireEvent.click(within(cad).getByRole('button', { name: 'Arm assembly' }))

    expect(p.onChoose).toHaveBeenCalledTimes(1)
    expect(p.onChoose).toHaveBeenCalledWith([])
  })

  it('keeps a robot row with no parts as plain text', () => {
    render(<BenchPicker {...props([item('gone-robot', 'robot', 1)], [])} />)
    const [row] = rows(openList('No longer available'))

    expect(row.querySelector('.bench-picker__name')?.tagName).toBe('SPAN')
    expect(row.querySelector('button.bench-picker__name')).toBeNull()
  })
})

// SOLUSDEV-330 P8-17 (8.4): a robot "Show on Live Bench" kept on the bench as Not connected
// has a `[Connect]` button on its row, until a session carries it.
describe('BenchPicker: a robot kept as Not connected', () => {
  const kept: BenchItem = { id: ROVER, kind: 'robot', via: 'show', added_at: 1 }
  const offline = [view('elbow', { status: notConnected }), view('wrist', { status: notConnected })]
  const session = (link: string): BenchSession =>
    ({
      id: 's1',
      status: 'active',
      link,
      mine: true,
      label: 'rover',
      part_ids: [],
      subject: { kind: 'robot', root_id: ROVER, name: 'Rover', part_ids: [] }
    }) as unknown as BenchSession

  it('reads Not connected with a soft small Connect named after the robot', () => {
    const onConnect = vi.fn()
    render(<BenchPicker {...props([kept], offline, { onConnect })} />)
    const [row] = rows(openList('Rover'))
    const button = within(row).getByRole('button', { name: 'Connect Rover' })

    expect(row).toHaveTextContent('Not connected')
    expect(button.tagName).toBe('BUTTON')
    expect(button).toHaveAttribute('type', 'button')
    expect(button).toHaveTextContent(/^Connect$/)
    fireEvent.click(button)
    expect(onConnect).toHaveBeenCalledExactlyOnceWith(kept)
  })

  it('has no button while a session carries the robot, and one when that session is dead', () => {
    const onConnect = vi.fn()
    const { unmount } = render(
      <BenchPicker {...props([kept], offline, { onConnect }, [session('connected')])} />
    )
    expect(
      within(rows(openList('Rover'))[0]).queryByRole('button', { name: /^Connect/ })
    ).toBeNull()
    unmount()

    render(<BenchPicker {...props([kept], offline, { onConnect }, [session('disconnected')])} />)
    expect(
      within(rows(openList('Rover'))[0]).getByRole('button', { name: 'Connect Rover' })
    ).toBeInTheDocument()
  })

  it('has no button on a robot the menu added, on a part, or without onConnect', () => {
    const items = [item(ROVER, 'robot', 1), { ...item('load', 'part', 2), via: 'show' as const }]
    const views = [...offline, lone('load', { status: notConnected })]
    const { unmount } = render(<BenchPicker {...props(items, views, { onConnect: vi.fn() })} />)
    expect(rows(openList('Rover and load'))).toHaveLength(2)
    expect(screen.queryByRole('button', { name: /^Connect/ })).toBeNull()
    unmount()

    render(<BenchPicker {...props([kept], offline)} />)
    openList('Rover')
    expect(screen.queryByRole('button', { name: /^Connect/ })).toBeNull()
  })

  it('names the robot as React text in the button', () => {
    const named = offline.map((v) => ({ ...v, robot_name: '<img src=x onerror=alert(1)>' }))
    render(<BenchPicker {...props([kept], named, { onConnect: vi.fn() })} />)
    const [row] = rows(openList('<img src=x onerror=alert(1)>'))

    expect(row.querySelector('img')).toBeNull()
    expect(
      within(row).getByRole('button', { name: 'Connect <img src=x onerror=alert(1)>' })
    ).toBeInTheDocument()
  })
})

describe('BenchPicker keyboard', () => {
  it('closes on Escape and gives the focus back to the picker', () => {
    render(<BenchPicker {...props([item('elbow', 'part', 1)], [lone('elbow')])} />)
    const trigger = screen.getByRole('button', { name: 'elbow' })
    trigger.focus()
    const list = openList('elbow')
    fireEvent.keyDown(within(list).getAllByRole('button')[0], { key: 'Escape' })
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(trigger).toHaveFocus()
    expect(trigger).toHaveAttribute('aria-expanded', 'false')
  })

  it('moves between the controls of the list with the arrow keys', () => {
    const items = [item('elbow', 'part', 1), item('imu', 'part', 2)]
    render(<BenchPicker {...props(items, [lone('elbow'), lone('imu')])} />)
    const list = openList('elbow and imu')
    const buttons = within(list).getAllByRole('button')
    expect(buttons[0]).toHaveFocus()
    fireEvent.keyDown(buttons[0], { key: 'ArrowDown' })
    expect(buttons[1]).toHaveFocus()
    fireEvent.keyDown(buttons[1], { key: 'ArrowUp' })
    expect(buttons[0]).toHaveFocus()
    fireEvent.keyDown(buttons[0], { key: 'ArrowUp' })
    expect(buttons[buttons.length - 1]).toHaveFocus()
  })
})
