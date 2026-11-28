// SOLUSDEV-330 P5-10: the lidar window (live-bench.md §6, "Lidar"): P5 gives it no scan source,
// so it reads `noScan`; a scan from a source is drawn on a 2D canvas in `--ok`; the closest
// object and its trace come from the part's `closest_range` signal in the ring; the footer reads
// the scan rate and the point count once a scan arrived.
import { act, fireEvent, render, screen } from '@testing-library/react'
import type { JSX } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchDeviceRecent } from '../../../lib/api/resources'
import { BenchRealtimeContext, type BenchRealtimeData } from '../BenchRealtime'
import { BENCH_COPY } from '../benchCopy.constants'
import type { BenchPart, PartView, PartViewChannel, SessionLink } from '../benchScreen.types'
import type { PartCheck, UnmetNeed } from '../data/benchChecksApi'
import { BenchRingContext, benchSampleRing } from '../data/benchSampleRing'
import { RecordedScanProvider } from '../media/RecordedScanContext'
import type { RecordedScanValue } from '../media/recordedScanPlayback'
import { fetchRecordedScans } from '../media/recordedScans'
import type { SensorReference } from '../runs/runsApi'
import { LidarWindow, type LidarWindowProps } from './LidarWindow'
import type { LidarScan, ScanSource } from './lidarScan'

vi.mock('../media/recordedScans', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../media/recordedScans')>()),
  fetchRecordedScans: vi.fn()
}))

vi.mock('./LidarPointsView', () => ({
  LidarPointsView: (props: { xyz: Float32Array }) => (
    <div data-testid="points-view" data-points={props.xyz.length / 3} />
  )
}))

const PART = '00000000-0000-4000-8000-000000000031'
const DEVICE = 'serial:ttyUSB1'
const DOT_COLOUR = 'dot-colour'
const BACKGROUND_COLOUR = 'background-colour'

const channel = (name: string, display: PartViewChannel['display'] = 'plot'): PartViewChannel => ({
  name,
  unit: 'm',
  display,
  range: null,
  role: null,
  declared: true,
  live: false
})
const view = (channels: PartViewChannel[]): PartView => ({
  entity_id: PART,
  name: 'bench lidar',
  model: null,
  root_id: PART,
  robot_id: null,
  robot_name: null,
  robot_in_graph: null,
  in_graph: true,
  plain: false,
  device_keys: [DEVICE],
  channels,
  limits: [],
  bands: [],
  status: { kind: 'connected', at: null, session_id: null },
  subassembly: null,
  cad_node_id: null,
  truncated: false
})
const part = (channels: PartViewChannel[]): BenchPart => ({
  partId: PART,
  itemId: PART,
  addedAt: 1,
  view: view(channels),
  kind: 'lidar'
})
const LINK: SessionLink = {
  source: DEVICE,
  device_ref: DEVICE,
  label: null,
  carrier: 'serial',
  status: 'connected',
  rate_hz: 10,
  packets: 20,
  dropped: 0,
  lost_pct: 0,
  last_at: null,
  resolved: true,
  brain_id: null,
  delay_ms: null,
  resets: 0,
  wraps: 0,
  clock: null
}
const closestDevices = (unit: string, values: number[]): BenchDeviceRecent[] => [
  {
    device_id: DEVICE,
    resolved_entity_id: PART,
    signals: [
      {
        signal: 'closest_range',
        points: values.map((value, i) => ({
          timestamp: `2026-11-18T10:00:0${i}Z`,
          value,
          unit
        }))
      }
    ]
  }
]
const realtime = (devices: BenchDeviceRecent[]): BenchRealtimeData => ({
  project: 'p1',
  ready: true,
  blocked: false,
  clock: 0,
  devices,
  receivedAt: 0,
  focused: null,
  events: [],
  eventsFailed: false
})

function polarScan(count: number): LidarScan {
  const angles = new Float32Array(count)
  const ranges = new Float32Array(count)
  for (let i = 0; i < count; i += 1) {
    angles[i] = (i / count) * 2 * Math.PI
    ranges[i] = 2
  }
  return { kind: 'scan', angles, ranges, at: 0 }
}

interface Feed {
  source: ScanSource
  emit: (scan: LidarScan) => void
  unsubscribe: ReturnType<typeof vi.fn>
}

function feed(): Feed {
  let listener: ((scan: LidarScan) => void) | null = null
  const unsubscribe = vi.fn(() => {
    listener = null
  })
  return {
    source: {
      subscribe: (next) => {
        listener = next
        return unsubscribe
      }
    },
    emit: (scan) => act(() => listener?.(scan)),
    unsubscribe
  }
}

function renderWindow(
  props: Partial<LidarWindowProps> = {},
  devices: BenchDeviceRecent[] = closestDevices('m', [0.9, 0.4])
): ReturnType<typeof render> {
  return render(
    <BenchRealtimeContext.Provider value={realtime(devices)}>
      <LidarWindow
        part={part([channel('closest_range')])}
        span={2}
        check={undefined}
        link={LINK}
        findings={[]}
        pick={undefined}
        onPick={vi.fn()}
        mountedAt={0}
        {...props}
      />
    </BenchRealtimeContext.Provider>
  )
}

interface Fill {
  style: unknown
  w: number
  h: number
}
let fills: Fill[] = []
let clock = 1_000_000

beforeEach(() => {
  fills = []
  clock = 1_000_000
  vi.spyOn(Date, 'now').mockImplementation(() => clock)
  benchSampleRing.reset()
  benchSampleRing.ingest('scope', closestDevices('m', [0.9, 0.4]), clock)
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(function (
    this: HTMLCanvasElement
  ) {
    const ctx = {
      canvas: this,
      fillStyle: '',
      fillRect(_x: number, _y: number, w: number, h: number) {
        fills.push({ style: ctx.fillStyle, w, h })
      }
    }
    return ctx as unknown as CanvasRenderingContext2D
  } as unknown as HTMLCanvasElement['getContext'])
  // The colours come from the page's CSS variables; the sentinels stand for `--ok` and `--bg`.
  const real = window.getComputedStyle.bind(window)
  vi.spyOn(window, 'getComputedStyle').mockImplementation((element, pseudo) => {
    const style = real(element, pseudo)
    const colours: Record<string, string> = { '--ok': DOT_COLOUR, '--bg': BACKGROUND_COLOUR }
    return new Proxy(style, {
      get(target, prop) {
        if (prop === 'getPropertyValue')
          return (name: string) => colours[name] ?? target.getPropertyValue(name)
        const value = Reflect.get(target, prop) as unknown
        return typeof value === 'function' ? value.bind(target) : value
      }
    })
  })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('LidarWindow', () => {
  it('is one lidar window of span 2 that reads noScan when no source feeds it', () => {
    renderWindow()
    const region = screen.getByRole('region', { name: 'bench lidar' })
    expect(region).toHaveAttribute('data-kind', 'lidar')
    expect(region).toHaveAttribute('data-span', '2')
    expect(screen.getByText('lidar')).toHaveClass('bench-window__kind')
    expect(screen.getByText(BENCH_COPY.lidar.noScan)).toBeInTheDocument()
    expect(document.querySelector('canvas')).toBeNull()
  })

  it('draws a fixture scan on a 2D canvas, the dots in the colour of --ok', () => {
    const { source, emit } = feed()
    renderWindow({ source })
    emit(polarScan(360))
    expect(screen.queryByText(BENCH_COPY.lidar.noScan)).toBeNull()
    expect(document.querySelector('canvas')).not.toBeNull()
    expect(fills).toHaveLength(361)
    expect(fills[0].style).toBe(BACKGROUND_COLOUR)
    expect(fills.slice(1).every((fill) => fill.style === DOT_COLOUR)).toBe(true)
  })

  it('draws the next scan over the last', () => {
    const { source, emit } = feed()
    renderWindow({ source })
    emit(polarScan(10))
    emit(polarScan(20))
    expect(fills.length).toBe(11 + 21)
  })

  it('hands a point cloud to the points viewer and reads its point count', async () => {
    const { source, emit } = feed()
    renderWindow({ source })
    emit({ kind: 'points', xyz: new Float32Array(12), at: 0 })
    expect(await screen.findByTestId('points-view')).toHaveAttribute('data-points', '4')
    expect(document.querySelector('canvas')).toBeNull()
    expect(document.querySelector('.bench-window__footer')).toHaveTextContent('4 points')
  })

  it('stops listening to its source when it unmounts', () => {
    const { source, unsubscribe } = feed()
    const { unmount } = renderWindow({ source })
    expect(unsubscribe).not.toHaveBeenCalled()
    unmount()
    expect(unsubscribe).toHaveBeenCalledTimes(1)
  })
})

describe('LidarWindow closest object', () => {
  it('reads the closest object and a trace from the closest_range signal of the ring', () => {
    renderWindow()
    expect(screen.getByText('closest object 0.4 m')).toHaveClass('bench-window__line')
    expect(document.querySelectorAll('.bench-plot')).toHaveLength(1)
  })

  it('reads a range streamed in millimetres in metres', () => {
    benchSampleRing.reset()
    const devices = closestDevices('mm', [900, 400])
    benchSampleRing.ingest('scope', devices, clock)
    renderWindow({}, devices)
    expect(screen.getByText('closest object 0.4 m')).toBeInTheDocument()
  })

  it('reads neither a line nor a trace while the part has streamed no closest range', () => {
    benchSampleRing.reset()
    renderWindow({ part: part([channel('closest_range')]) }, [])
    expect(document.querySelector('.bench-window__line')).toBeNull()
    expect(document.querySelector('.bench-plot')).toBeNull()
    expect(screen.getByText(BENCH_COPY.lidar.noScan)).toBeInTheDocument()
  })

  it('reads neither for a part with no closest_range channel', () => {
    benchSampleRing.reset()
    renderWindow({ part: part([]) }, [])
    expect(document.querySelector('.bench-window__line')).toBeNull()
    expect(screen.getByText(BENCH_COPY.lidar.noScan)).toBeInTheDocument()
  })

  it('reads no line for a range in a unit that is no length', () => {
    benchSampleRing.reset()
    const devices = closestDevices('kg', [1, 2])
    benchSampleRing.ingest('scope', devices, clock)
    renderWindow({}, devices)
    expect(document.querySelector('.bench-window__line')).toBeNull()
  })
})

// SOLUSDEV-330 P5-12 (spec 1.14 W3): the Set limits form also sits in a lidar window, shown only
// while the part's check lists an unmet `sensor_out_of_range` `closest_range.limit`.
describe('LidarWindow Set limits', () => {
  const need = (name: string, ruleId = 'sensor_out_of_range'): UnmetNeed => ({
    rule_id: ruleId,
    kind: 'fact',
    name,
    set_in: null,
    text: `${name} is not set`
  })
  const check = (unmet: UnmetNeed[]): PartCheck => ({
    part_id: PART,
    root_id: PART,
    channels: [],
    references: [],
    unmet,
    dropped: { off_unit: [], future: [] },
    rules_skipped: 0,
    truncated: false
  })

  it('shows the button for an unmet closest range limit and opens its one field', () => {
    renderWindow({ check: check([need('closest_range.limit')]) })
    fireEvent.click(screen.getByRole('button', { name: BENCH_COPY.camera.setLimits }))
    expect(
      screen.getByLabelText(BENCH_COPY.camera.limitLabels.closest_range_min_m)
    ).toBeInTheDocument()
    expect(screen.queryByLabelText(BENCH_COPY.camera.limitLabels.frame_rate_min_hz)).toBeNull()
  })

  it("shows no button for another rule's row, a position limit or no row", () => {
    renderWindow({ check: check([need('closest_range.limit', 'sensor_frozen')]) })
    renderWindow({ check: check([need('position.limit')]) })
    renderWindow({ check: undefined })
    expect(screen.queryByRole('button', { name: BENCH_COPY.camera.setLimits })).toBeNull()
  })
})

describe('LidarWindow footer', () => {
  it('is the ordinary footer while no scan has arrived', () => {
    renderWindow()
    expect(document.querySelector('.bench-window__footer')).toHaveTextContent(
      `10 Hz · 0 dropped · via ${DEVICE}`
    )
  })

  it('reads only the point count after the first scan, the rate from the second on', () => {
    const { source, emit } = feed()
    renderWindow({ source })
    emit(polarScan(360))
    expect(document.querySelector('.bench-window__footer')).toHaveTextContent(/^360 points$/)
    clock += 100
    emit(polarScan(360))
    expect(document.querySelector('.bench-window__footer')).toHaveTextContent(
      /^10 Hz · 360 points$/
    )
  })

  it('reads no data yet when nothing arrived and the ring holds nothing', () => {
    benchSampleRing.reset()
    renderWindow({}, [])
    expect(document.querySelector('.bench-window__footer')).toHaveTextContent('no data yet')
  })
})

// SOLUSDEV-330 P6-24 (spec 1.15 "The scans route"): under a recording the window draws the scan
// the run's scan context answers at the playhead; its line reads the recorded rate and the point
// count, and the frame has no wall-clock freshness (the recording, not the clock, drives it).
const STARTED = '2026-11-20T10:00:00.000Z'
const T0 = Date.parse(STARTED)
const LIDAR_ROW: SensorReference = {
  artifact_id: 's1',
  timestamp: STARTED,
  kind: 'lidar',
  device_id: DEVICE,
  segment: {
    from_at: STARTED,
    to_at: '2026-11-20T10:01:00.000Z',
    codec: 'solus.scan',
    producer: 'recording'
  }
}

/** An SSC1 polar body: `count` scans 100 ms apart from `fromMs`, 360 ranges of 2 m each. */
function scansBody(fromMs: number, count: number): ArrayBuffer {
  const ranges = 360
  const per = 24 + 4 * ranges
  const out = new Uint8Array(8 + per * count)
  const bytes = new DataView(out.buffer)
  out.set([0x53, 0x53, 0x43, 0x31, 0, 1, 0, 0])
  for (let i = 0; i < count; i += 1) {
    const at = 8 + i * per
    bytes.setUint32(at, 20 + 4 * ranges)
    bytes.setBigInt64(at + 4, BigInt((T0 + fromMs + i * 100) * 1000))
    bytes.setFloat32(at + 16, (2 * Math.PI) / ranges, true)
    bytes.setUint32(at + 20, ranges, true)
    for (let r = 0; r < ranges; r += 1) bytes.setFloat32(at + 24 + 4 * r, 2, true)
  }
  return out.buffer
}

const scanValue = (playheadMs: number): RecordedScanValue => ({
  projectId: 'p1',
  runId: 'run-1',
  startedAt: STARTED,
  sensors: [LIDAR_ROW],
  playheadMs,
  channels: []
})

function recordedTree(playheadMs: number): JSX.Element {
  return (
    <BenchRealtimeContext.Provider value={realtime(closestDevices('m', [0.9]))}>
      <BenchRingContext.Provider value={{ ring: benchSampleRing, driven: 'recording' }}>
        <RecordedScanProvider value={scanValue(playheadMs)}>
          <LidarWindow
            part={part([channel('scan', 'scan'), channel('closest_range')])}
            span={2}
            check={undefined}
            link={null}
            findings={[]}
            pick={undefined}
            onPick={vi.fn()}
            mountedAt={0}
          />
        </RecordedScanProvider>
      </BenchRingContext.Provider>
    </BenchRealtimeContext.Provider>
  )
}

describe('LidarWindow under a recording', () => {
  beforeEach(() => {
    vi.mocked(fetchRecordedScans)
      .mockReset()
      .mockImplementation(async (_p, _r, _a, ask) => scansBody(ask.fromMs, 20))
  })

  it('draws the scan at the playhead and reads the recorded rate and points', async () => {
    render(recordedTree(5000))
    await act(async () => {})

    expect(fetchRecordedScans).toHaveBeenCalledTimes(1)
    expect(document.querySelector('canvas.bench-lidar__canvas')).not.toBeNull()
    expect(fills.filter((f) => f.style === DOT_COLOUR).length).toBeGreaterThan(300)
    expect(document.querySelector('.bench-lidar__recorded')).toHaveTextContent(
      /^10 Hz · 360 points$/
    )
    expect(screen.queryByText(BENCH_COPY.lidar.noScan)).toBeNull()
  })

  it('has no wall-clock freshness: an hour later the window is not stale', async () => {
    const { rerender } = render(recordedTree(5000))
    await act(async () => {})
    clock += 3_600_000
    rerender(recordedTree(5100))
    await act(async () => {})

    expect(document.querySelector('[data-stale]')).toBeNull()
    expect(document.querySelector('.bench-window__footer')).toHaveTextContent(
      BENCH_COPY.session.drivenByRecording
    )
    expect(document.querySelector('.bench-lidar__recorded')).toHaveTextContent('360 points')
  })

  it('P11-B item 3: before a scan is at the playhead it does not claim there is no scan', () => {
    vi.mocked(fetchRecordedScans).mockImplementation(() => new Promise(() => undefined))
    render(recordedTree(5000))

    expect(screen.getByText(BENCH_COPY.lidar.noScanAtPlayhead)).toBeInTheDocument()
    expect(screen.queryByText(BENCH_COPY.lidar.noScan)).toBeNull()
    expect(document.querySelector('.bench-lidar__recorded')).toBeNull()
  })

  it('reads no scans without a recording: the live window asks nothing', () => {
    renderWindow()
    expect(fetchRecordedScans).not.toHaveBeenCalled()
    expect(document.querySelector('.bench-lidar__recorded')).toBeNull()
  })
})
