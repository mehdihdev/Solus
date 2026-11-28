// SOLUSDEV-330 P6-23 (spec 1.19 "Raw channels rows", "[Map] only shows SOL's card"; live-bench.md
// §6 "Raw channels in a recording"): a row for every channel with no part, in the stored order;
// `[Map]` on a row SOL parked a card for, which shows the card and sends nothing; `[View raw]`
// elsewhere, which scrolls the timeline to the device's raw row.
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  within,
  type RenderResult
} from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { PendingConfirmation } from '../../../lib/api/solStream'
import { openSidebar } from '../../sol/sidebar/sidebarActions'
import {
  EMPTY_SESSION,
  selectConversation,
  sendMessage,
  useSolChatStore,
  type ChatItem
} from '../../sol/solChatStore'
import { BENCH_COPY } from '../benchCopy.constants'
import type { RecordedGroup, RecordedRow } from '../sessions/recordedSessionModel'
import type { RecordingChannel, RecordingTopics } from './recordingApi'
import { RecordingRawChannels } from './RecordingRawChannels'

vi.mock('../../sol/sidebar/sidebarActions', () => ({ openSidebar: vi.fn() }))
vi.mock('../../sol/solChatStore', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../sol/solChatStore')>()),
  selectConversation: vi.fn(),
  sendMessage: vi.fn()
}))

const RAW = BENCH_COPY.recording.raw
const PROJECT = 'project-1'
const ELBOW = '/joint_states/elbow'

function channel(
  deviceId: string,
  kind: RecordingChannel['kind'],
  extra: Partial<RecordingChannel> = {}
): RecordingChannel {
  return {
    deviceId,
    topic: deviceId,
    type: 'sensor_msgs/msg/JointState',
    kind,
    count: 100,
    rateHz: 50,
    firstAt: null,
    lastAt: null,
    signals: [],
    reason: kind === 'raw' ? 'no_definition' : null,
    partId: null,
    ...extra
  }
}

const CHANNELS: RecordingChannel[] = [
  channel('/camera/image_raw', 'camera', { type: 'sensor_msgs/msg/Image', rateHz: 29.97 }),
  channel('/cmd_vel', 'scalar', { partId: 'part-base' }),
  channel('/imu/data', 'scalar', { type: 'sensor_msgs/msg/Imu', rateHz: 9.96 }),
  channel(ELBOW, 'scalar', { topic: '/joint_states' }),
  channel('/once', 'raw', { type: 'custom/msg/Thing', count: 1, rateHz: 3 }),
  channel('/scan', 'lidar', { type: 'sensor_msgs/msg/LaserScan', rateHz: null })
]

function topics(channels = CHANNELS): RecordingTopics {
  return {
    fileName: 'run.db3',
    format: 'ros2_db3',
    durationMs: 60_000,
    rebased: false,
    channels,
    channelsCut: 0,
    namesRefused: 0,
    messagesLate: 0,
    stop: null,
    judged: 'done',
    unchecked: 0,
    robotHintName: null,
    robotHintOverlap: 0,
    candidates: { '/imu/data': ['imu'], [ELBOW]: ['elbow'] }
  }
}

function rawRow(deviceId: string): RecordedRow {
  return {
    key: `device:${deviceId}`,
    partId: null,
    name: deviceId,
    kind: 'raw',
    deviceId,
    signals: [],
    findingIds: []
  }
}

const GROUPS: RecordedGroup[] = [
  {
    key: 'unmapped',
    label: 'Not mapped to a part',
    open: true,
    rows: [rawRow('/imu/data'), rawRow(ELBOW), rawRow('/once')]
  }
]

function mapCard(id: string, after: string, tool = 'bench.map_channel'): PendingConfirmation {
  return {
    confirmationId: id,
    tool,
    summary: 'Add one name the part answers to',
    preview: [{ label: 'elbow', before: 'no part', after }]
  }
}

function seed(confirmations: PendingConfirmation[]): void {
  const item: ChatItem = {
    id: 'm1',
    role: 'assistant',
    content: '',
    citations: [],
    trace: [],
    pending: false,
    error: null,
    confirmations
  }
  useSolChatStore.setState({
    sessions: { [PROJECT]: { ...EMPTY_SESSION, conversationId: 'conv-1', items: [item] } }
  })
}

interface TimelineRig {
  ref: { current: HTMLDivElement }
  scrolled: string[]
}

function timelineWith(deviceIds: string[]): TimelineRig {
  const el = document.createElement('div')
  const scrolled: string[] = []
  for (const id of deviceIds) {
    const row = document.createElement('div')
    row.setAttribute('data-row', `device:${id}`)
    row.scrollIntoView = () => scrolled.push(id)
    el.appendChild(row)
  }
  return { ref: { current: el }, scrolled }
}

function renderRaw(channels = CHANNELS, timeline = timelineWith([])): RenderResult {
  return render(
    <RecordingRawChannels
      projectId={PROJECT}
      topics={topics(channels)}
      groups={GROUPS}
      timeline={timeline.ref}
    />
  )
}

const rows = (): HTMLElement[] => screen.getAllByRole('listitem')
const rowOf = (deviceId: string): HTMLElement => {
  const row = rows().find((r) => r.getAttribute('data-device') === deviceId)
  if (!row) throw new Error(`no row for ${deviceId}`)
  return row
}

beforeEach(() => {
  vi.mocked(openSidebar).mockReset()
  vi.mocked(selectConversation).mockReset()
  vi.mocked(sendMessage).mockReset()
  useSolChatStore.setState({ sessions: {} })
})
afterEach(cleanup)

describe('RecordingRawChannels', () => {
  it('a row for every channel with no part, whatever its kind, in the stored order', () => {
    renderRaw()
    expect(screen.getByRole('heading', { name: RAW.title(5) })).toBeTruthy()
    expect(rows().map((r) => r.getAttribute('data-device'))).toEqual([
      '/camera/image_raw',
      '/imu/data',
      ELBOW,
      '/once',
      '/scan'
    ])
    expect(rows().some((r) => r.textContent?.includes('/cmd_vel'))).toBe(false)
  })

  it('each row: the channel in mono, type · rate (rounded; none under two messages), No part', () => {
    renderRaw()
    const imu = rowOf('/imu/data')
    const mono = imu.querySelector('.font-mono')
    expect(mono?.textContent).toBe('/imu/data')
    expect(within(imu).getByText(RAW.typeRate('sensor_msgs/msg/Imu', 10))).toBeTruthy()
    expect(within(imu).getByText(RAW.noPart)).toBeTruthy()
    const camera = rowOf('/camera/image_raw')
    expect(within(camera).getByText(RAW.typeRate('sensor_msgs/msg/Image', 30))).toBeTruthy()
    expect(within(rowOf('/once')).getByText('custom/msg/Thing')).toBeTruthy()
    expect(within(rowOf('/scan')).getByText('sensor_msgs/msg/LaserScan')).toBeTruthy()
  })

  it('a split channel reads its device id, which is what the card names', () => {
    renderRaw()
    expect(rowOf(ELBOW).querySelector('.font-mono')?.textContent).toBe(ELBOW)
  })
})

describe('RecordingRawChannels: [Map] shows SOL’s parked card', () => {
  it('a row with a parked map_channel card has the accent and [Map]; others [View raw]', () => {
    seed([mapCard('c1', `ros2 · ${ELBOW}`)])
    renderRaw()
    const elbow = rowOf(ELBOW)
    expect(elbow.className).toContain('recording-raw__row--card')
    expect(within(elbow).getByRole('button', { name: RAW.map })).toBeTruthy()
    expect(within(elbow).queryByRole('button', { name: RAW.viewRaw })).toBeNull()
    // Candidates without a card are not a card.
    const imu = rowOf('/imu/data')
    expect(imu.className).not.toContain('recording-raw__row--card')
    expect(within(imu).getByRole('button', { name: RAW.viewRaw })).toBeTruthy()
    expect(screen.getAllByRole('button', { name: RAW.map })).toHaveLength(1)
  })

  it("another tool's card or a cut row marks nothing", () => {
    seed([
      mapCard('c1', `ros2 · ${ELBOW}`, 'bench.set_baseline'),
      mapCard('c2', 'ros2 · /joint_states/elb')
    ])
    renderRaw()
    expect(screen.queryByRole('button', { name: RAW.map })).toBeNull()
  })

  it('[Map] shows the card and nothing else: no turn is sent', () => {
    seed([mapCard('c1', `ros2 · ${ELBOW}`)])
    renderRaw()
    fireEvent.click(within(rowOf(ELBOW)).getByRole('button', { name: RAW.map }))
    expect(openSidebar).toHaveBeenCalledWith('bench', 'button')
    expect(sendMessage).not.toHaveBeenCalled()
  })

  it('a decided card no longer marks its row', () => {
    seed([mapCard('c1', `ros2 · ${ELBOW}`)])
    renderRaw()
    expect(within(rowOf(ELBOW)).getByRole('button', { name: RAW.map })).toBeTruthy()
    act(() => seed([]))
    expect(within(rowOf(ELBOW)).queryByRole('button', { name: RAW.map })).toBeNull()
    expect(within(rowOf(ELBOW)).getByRole('button', { name: RAW.viewRaw })).toBeTruthy()
  })
})

describe('RecordingRawChannels: [View raw], names and the window', () => {
  it('[View raw] scrolls the timeline to the device raw row', () => {
    const timeline = timelineWith(['/imu/data', ELBOW])
    renderRaw(CHANNELS, timeline)
    fireEvent.click(within(rowOf('/imu/data')).getByRole('button', { name: RAW.viewRaw }))
    expect(timeline.scrolled).toEqual(['/imu/data'])
  })

  it('[View raw] is disabled with No series to show for a channel with no raw row', () => {
    renderRaw()
    for (const deviceId of ['/camera/image_raw', '/scan']) {
      const button = within(rowOf(deviceId)).getByRole('button', { name: RAW.viewRaw })
      expect((button as HTMLButtonElement).disabled).toBe(true)
      expect(button.getAttribute('title')).toBe(RAW.noSeries)
    }
    const imu = within(rowOf('/imu/data')).getByRole('button', { name: RAW.viewRaw })
    expect((imu as HTMLButtonElement).disabled).toBe(false)
  })

  it('names are text: a topic named like markup renders as text', () => {
    const evil = '<img src=x onerror=alert(1)>'
    const { container } = renderRaw([channel(evil, 'raw', { type: evil })])
    expect(container.querySelector('img')).toBeNull()
    expect(rowOf(evil).querySelector('.font-mono')?.textContent).toBe(evil)
  })

  it('no unmapped channel: no window', () => {
    const { container } = renderRaw([channel('/cmd_vel', 'scalar', { partId: 'part-base' })])
    expect(container.firstChild).toBeNull()
  })

  it('sits in the grid at span 4', () => {
    const { container } = renderRaw()
    expect(container.querySelector('[data-span="4"]')).not.toBeNull()
  })
})
