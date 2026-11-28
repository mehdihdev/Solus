// SOLUSDEV-330 P2-20: the Raw channels window (live-bench.md §6, "Raw channels"): one row per
// signal of a device that resolves to no part, its latest number and rate from the client ring,
// the verdict `No part` and `View raw`. Mapping a channel is P6: no Map button.
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchDeviceRecent } from '../../../lib/api/resources'
import type { SessionLink } from '../benchScreen.types'
import { benchSampleRing } from '../data/benchSampleRing'
import { rawChannelRows } from './benchPanelRows'
import { RawChannelsWindow } from './RawChannelsWindow'

const css = fs.readFileSync(
  path.join(path.dirname(fileURLToPath(import.meta.url)), 'benchPanels.css'),
  'utf8'
)

const BASE = Date.UTC(2026, 10, 18, 10, 0, 0)
const STEP_MS = 20
const COUNT = 300

const points = (last: number): { timestamp: string; value: number }[] =>
  Array.from({ length: COUNT }, (_, i) => ({
    timestamp: new Date(BASE + i * STEP_MS).toISOString(),
    value: i === COUNT - 1 ? last : 0
  }))

const DEVICES: BenchDeviceRecent[] = [
  {
    device_id: 'serial:ttyACM0',
    resolved_entity_id: null,
    signals: [
      { signal: 'a0', points: points(12) },
      { signal: 'a1', points: points(3) }
    ]
  },
  {
    device_id: 'serial:ttyUSB0/elbow',
    resolved_entity_id: '00000000-0000-4000-8000-000000000012',
    signals: [{ signal: 'elbow.position', points: points(1) }]
  },
  {
    device_id: 'udp:board',
    resolved_entity_id: null,
    signals: [{ signal: '<i>x</i>', points: [] }]
  }
]

/** The board's link counts its 50 Hz (the rate a row reads). */
const show = (devices: BenchDeviceRecent[] = DEVICES): void => {
  const links = [link('serial:ttyACM0', 50)]
  render(<RawChannelsWindow rows={rawChannelRows(devices)} links={links} span={4} />)
}

beforeEach(() => {
  benchSampleRing.reset()
  benchSampleRing.ingest('scope', DEVICES, Date.now())
})

describe('rawChannelRows', () => {
  it('lists every signal of a device that resolves to no part', () => {
    expect(rawChannelRows(DEVICES)).toEqual([
      { deviceId: 'serial:ttyACM0', signal: 'a0' },
      { deviceId: 'serial:ttyACM0', signal: 'a1' },
      { deviceId: 'udp:board', signal: '<i>x</i>' }
    ])
    expect(rawChannelRows([])).toEqual([])
  })
})

describe('RawChannelsWindow', () => {
  it('is titled by its row count with the raw kind word', () => {
    show()
    const frame = screen.getByRole('region', { name: 'Raw channels · 3' })
    expect(frame).toHaveAttribute('data-kind', 'raw')
    expect(frame).toHaveAttribute('data-span', '4')
    expect(within(frame).getByText('raw')).toBeInTheDocument()
  })

  it('reads each row as device · signal, number · rate, and No part', () => {
    show()
    const row = screen.getByText('serial:ttyACM0 · a0').closest('li') as HTMLElement
    expect(within(row).getByText('12 · 50 Hz')).toBeInTheDocument()
    expect(within(row).getByText('No part')).toBeInTheDocument()
    expect(screen.getAllByText('No part')).toHaveLength(3)
  })

  it('reads no data yet for a signal with nothing in the ring', () => {
    show()
    const row = screen.getByText('udp:board · <i>x</i>').closest('li') as HTMLElement
    expect(within(row).getByText('no data yet')).toBeInTheDocument()
  })

  it('opens a plot under the row with View raw', () => {
    show()
    const row = screen.getByText('serial:ttyACM0 · a0').closest('li') as HTMLElement
    const button = within(row).getByRole('button', { name: 'View raw' })
    expect(button).toHaveAttribute('aria-expanded', 'false')
    expect(row.querySelector('.bench-plot')).toBeNull()
    fireEvent.click(button)
    expect(button).toHaveAttribute('aria-expanded', 'true')
    expect(row.querySelector('.bench-plot')).not.toBeNull()
    fireEvent.click(button)
    expect(row.querySelector('.bench-plot')).toBeNull()
  })

  it('offers no Map button', () => {
    show()
    expect(screen.queryByRole('button', { name: /map/i })).toBeNull()
    expect(screen.getAllByRole('button', { name: 'View raw' })).toHaveLength(3)
  })

  it('renders names as text', () => {
    show()
    expect(document.querySelector('i')).toBeNull()
  })
})

const link = (source: string, rate: number | null): SessionLink => ({
  source,
  device_ref: source,
  label: null,
  carrier: 'serial',
  status: 'connected',
  rate_hz: rate,
  packets: 0,
  dropped: 0,
  lost_pct: 0,
  last_at: null,
  resolved: false,
  brain_id: null,
  delay_ms: null,
  resets: 0,
  wraps: 0,
  clock: null
})

/** The stream's frames (`livebench/stream.py`): every 100 ms the last 8 s, cut to 128 points. */
function streamFrames(deviceId: string, hz: number, seconds: number): void {
  const step = 1000 / hz
  const downsample = <T,>(points: T[], limit: number): T[] =>
    points.length <= limit
      ? points
      : Array.from(
          { length: limit },
          (_, i) => points[Math.floor((i * (points.length - 1)) / (limit - 1))]
        )
  for (let now = 0; now <= seconds * 1000; now += 100) {
    const all = Array.from({ length: Math.floor(now / step) + 1 }, (_, i) => i * step).filter(
      (t) => t >= now - 8000
    )
    const points = downsample(all, 128).map((t) => ({
      timestamp: new Date(BASE + t).toISOString(),
      value: 512
    }))
    benchSampleRing.ingest(
      'scope',
      [{ device_id: deviceId, resolved_entity_id: null, signals: [{ signal: 'a0', points }] }],
      Date.now()
    )
  }
}

describe('RawChannelsWindow: the rate is the link’s count', () => {
  const rows = [{ deviceId: 'serial:ttyACM0', signal: 'a0' }]

  beforeEach(() => {
    benchSampleRing.reset()
    streamFrames('serial:ttyACM0', 50, 10)
  })

  it('reads the link’s 50 Hz for a 50 Hz board, whatever the ring’s point density', () => {
    render(<RawChannelsWindow rows={rows} links={[link('serial:ttyACM0', 50)]} span={4} />)
    expect(screen.getByText('512 · 50 Hz')).toHaveClass('bench-raw__reading')
  })

  // bench-sessions.md §7: a board's row counts only the packets that resolved; a device that
  // resolved to nothing is counted in its own row (resolved false), listed after the board's.
  const under = [{ deviceId: 'serial:ttyACM0/arm', signal: 'a0' }]
  const boardRow = (): SessionLink => ({ ...link('serial:ttyACM0', 100), resolved: true })

  it('reads the device’s own unresolved row, not the busier board row before it', () => {
    streamFrames('serial:ttyACM0/arm', 50, 2)
    const links = [boardRow(), link('serial:ttyACM0/arm', 10)]
    render(<RawChannelsWindow rows={under} links={links} span={4} />)
    expect(screen.getByText('512 · 10 Hz')).toHaveClass('bench-raw__reading')
  })

  it('shows the value alone under a board that has only its resolved row', () => {
    streamFrames('serial:ttyACM0/arm', 50, 2)
    render(<RawChannelsWindow rows={under} links={[boardRow()]} span={4} />)
    expect(screen.getByText('512')).toHaveClass('bench-raw__reading')
    expect(document.body.textContent).not.toMatch(/Hz/)
  })

  it('never reads a resolved row of the device id itself', () => {
    const resolvedOwn = { ...link('serial:ttyACM0', 50), resolved: true }
    render(<RawChannelsWindow rows={rows} links={[resolvedOwn]} span={4} />)
    expect(screen.getByText('512')).toHaveClass('bench-raw__reading')
  })

  it('never reads the link of another board', () => {
    render(<RawChannelsWindow rows={rows} links={[link('serial:ttyACM01', 50)]} span={4} />)
    expect(screen.getByText('512')).toHaveClass('bench-raw__reading')
  })

  it('shows the value alone with no link, or a link that counted no rate', () => {
    const { unmount } = render(<RawChannelsWindow rows={rows} links={[]} span={4} />)
    expect(screen.getByText('512')).toHaveClass('bench-raw__reading')
    unmount()
    render(<RawChannelsWindow rows={rows} links={[link('serial:ttyACM0', null)]} span={4} />)
    expect(screen.getByText('512')).toHaveClass('bench-raw__reading')
    expect(document.body.textContent).not.toMatch(/Hz/)
  })
})

describe('RawChannelsWindow: a channel that stopped', () => {
  const rows = [{ deviceId: 'serial:ttyACM0', signal: 'a0' }]
  const T = Date.UTC(2026, 10, 19, 10, 0, 0)

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date', 'setInterval', 'clearInterval'] })
    vi.setSystemTime(T)
    benchSampleRing.reset()
    benchSampleRing.ingest('scope', [DEVICES[0]], Date.now())
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  const row = (): HTMLElement =>
    screen.getByText('serial:ttyACM0 · a0').closest('li') as HTMLElement

  it('greys a row whose last sample arrived more than 3 s ago and reads last data for the rate', () => {
    render(<RawChannelsWindow rows={rows} links={[link('serial:ttyACM0', 50)]} span={4} />)
    act(() => void vi.advanceTimersByTime(4_000))
    expect(row()).toHaveClass('bench-raw__row--stale')
    expect(within(row()).getByText('12 · last data 4 s ago')).toHaveClass('bench-raw__reading')
    expect(row()).not.toHaveTextContent('Hz')
  })

  it('keeps a row live within 3 s', () => {
    render(<RawChannelsWindow rows={rows} links={[link('serial:ttyACM0', 50)]} span={4} />)
    act(() => void vi.advanceTimersByTime(1_000))
    expect(row()).not.toHaveClass('bench-raw__row--stale')
    expect(within(row()).getByText('12 · 50 Hz')).toBeInTheDocument()
  })

  it('greys its rows with the muted token', () => {
    expect(css).toMatch(/\.bench-raw__row--stale[^{]*\{[^}]*color:\s*var\(--mut\)/)
  })
})
