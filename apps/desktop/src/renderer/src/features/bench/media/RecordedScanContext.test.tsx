// SOLUSDEV-330 P6-24: what a replayed lidar window knows of the run's scans (spec 1.15 "The scans
// route"). Under the provider, a lidar device's segment covering the playhead is read 2 s ahead
// (times from `started_at`), the scan nearest the playhead is answered with the recorded rate, a
// seek (a move back, or out of what was read) clears it at once and reads from the playhead;
// outside a provider, and for a device with no lidar row, the hook answers null. The provider
// also answers a channel's topic from the topics read (the camera window's label).
import { act, render, screen } from '@testing-library/react'
import type { JSX } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { RecordingChannel } from '../recordings/recordingApi'
import type { SensorReference } from '../runs/runsApi'
import { RecordedScanProvider } from './RecordedScanContext'
import { useRecordedScan, useRecordedTopic, type RecordedScanValue } from './recordedScanPlayback'
import { fetchRecordedScans } from './recordedScans'

vi.mock('./recordedScans', async (importOriginal) => ({
  ...(await importOriginal<typeof import('./recordedScans')>()),
  fetchRecordedScans: vi.fn()
}))

const fetchScans = vi.mocked(fetchRecordedScans)
const STARTED = '2026-11-20T10:00:00.000Z'
const T0 = Date.parse(STARTED)
const DEVICE = '/scan'

const LIDAR_ROW: SensorReference = {
  artifact_id: 's1',
  timestamp: STARTED,
  kind: 'lidar',
  device_id: DEVICE,
  segment: {
    from_at: STARTED,
    to_at: '2026-11-20T10:01:00.000Z',
    codec: 'solus.scan',
    producer: 'recording',
    frame_count: 600
  }
}

const channel = (deviceId: string, topic: string): RecordingChannel => ({
  deviceId,
  topic,
  type: 'sensor_msgs/msg/LaserScan',
  kind: 'lidar',
  count: 120,
  rateHz: 10,
  firstAt: STARTED,
  lastAt: STARTED,
  signals: [],
  reason: null,
  partId: 'p1'
})

/** An SSC1 polar body of scans 100 ms apart from `fromMs`, each `points` ranges long. */
function scansBody(fromMs: number, count: number, points = 4): ArrayBuffer {
  const per = 12 + 12 + 4 * points
  const out = new Uint8Array(8 + per * count)
  const view = new DataView(out.buffer)
  out.set([0x53, 0x53, 0x43, 0x31, 0, 1, 0, 0])
  for (let i = 0; i < count; i += 1) {
    const at = 8 + i * per
    view.setUint32(at, 8 + 12 + 4 * points)
    view.setBigInt64(at + 4, BigInt((T0 + fromMs + i * 100) * 1000))
    view.setUint32(at + 12 + 8, points, true)
  }
  return out.buffer
}

function value(playheadMs: number, sensors = [LIDAR_ROW]): RecordedScanValue {
  return {
    projectId: 'p1',
    runId: 'run-1',
    startedAt: STARTED,
    sensors,
    playheadMs,
    channels: [channel(DEVICE, '/scan'), channel('/camera/image_raw', '/camera/image_raw')]
  }
}

function Probe({ deviceId }: { deviceId: string | null }): JSX.Element {
  const read = useRecordedScan(deviceId)
  if (read === null) return <p>none</p>
  const at = read.scan === null ? 'no scan' : String(read.scan.at - T0)
  return (
    <p>
      {at} · {read.rateHz === null ? 'no rate' : `${Math.round(read.rateHz)} Hz`}
    </p>
  )
}

function TopicProbe({ deviceId }: { deviceId: string }): JSX.Element {
  return <p>{useRecordedTopic(deviceId) ?? 'no topic'}</p>
}

const tree = (playheadMs: number, deviceId: string | null = DEVICE): JSX.Element => (
  <RecordedScanProvider value={value(playheadMs)}>
    <Probe deviceId={deviceId} />
  </RecordedScanProvider>
)

const flush = (): Promise<void> => act(async () => {})

beforeEach(() => {
  fetchScans.mockReset().mockImplementation(async (_p, _r, _a, ask) => scansBody(ask.fromMs, 20))
})

describe('useRecordedScan', () => {
  it('answers null outside a provider and for a device with no lidar row', () => {
    render(<Probe deviceId={DEVICE} />)
    expect(screen.getByText('none')).toBeInTheDocument()
    render(tree(5000, '/camera/image_raw'))
    expect(screen.getAllByText('none')).toHaveLength(2)
    expect(fetchScans).not.toHaveBeenCalled()
  })

  it('reads 2 s ahead of the playhead and answers the scan nearest it, with the recorded rate', async () => {
    const { rerender } = render(tree(5000))
    await flush()

    expect(fetchScans).toHaveBeenCalledTimes(1)
    expect(fetchScans.mock.calls[0].slice(0, 4)).toEqual([
      'p1',
      'run-1',
      's1',
      { fromMs: 5000, toMs: 7000 }
    ])
    expect(fetchScans.mock.calls[0][4]?.signal).toBeInstanceOf(AbortSignal)
    expect(screen.getByText('5000 · 10 Hz')).toBeInTheDocument()

    rerender(tree(5340))
    await flush()
    expect(screen.getByText('5300 · 10 Hz')).toBeInTheDocument()
    expect(fetchScans).toHaveBeenCalledTimes(1)
  })

  it('reads the next 2 s near the end of the last read', async () => {
    const { rerender } = render(tree(5000))
    await flush()
    rerender(tree(6100))
    await flush()

    expect(fetchScans).toHaveBeenCalledTimes(2)
    expect(fetchScans.mock.calls[1][3]).toEqual({ fromMs: 7000, toMs: 9000 })
  })
})

describe('useRecordedScan: seeks, failures and leaving', () => {
  it('clears the scan on a seek back, at once, and reads from the playhead', async () => {
    const { rerender } = render(tree(5000))
    await flush()
    let land: (body: ArrayBuffer) => void = () => undefined
    fetchScans.mockImplementationOnce(() => new Promise((resolve) => (land = resolve)))
    rerender(tree(1000))
    await flush()

    expect(screen.getByText('no scan · no rate')).toBeInTheDocument()
    expect(fetchScans.mock.calls[1][3]).toEqual({ fromMs: 1000, toMs: 3000 })
    await act(async () => land(scansBody(1000, 20)))
    expect(screen.getByText('1000 · 10 Hz')).toBeInTheDocument()
  })

  it('drops a read a seek overtook', async () => {
    let land: (body: ArrayBuffer) => void = () => undefined
    fetchScans.mockImplementationOnce(() => new Promise((resolve) => (land = resolve)))
    const { rerender } = render(tree(5000))
    await flush()
    rerender(tree(20_000))
    await flush()
    await act(async () => land(scansBody(5000, 20)))

    expect(screen.getByText('20000 · 10 Hz')).toBeInTheDocument()
  })

  it('answers no scan when a read fails or its body is refused, and reads no more till a seek', async () => {
    fetchScans.mockResolvedValue(new ArrayBuffer(3))
    const { rerender } = render(tree(5000))
    await flush()
    rerender(tree(6500))
    await flush()

    expect(screen.getByText('no scan · no rate')).toBeInTheDocument()
    expect(fetchScans).toHaveBeenCalledTimes(1)
  })

  it('answers no scan once the playhead leaves every segment', async () => {
    const { rerender } = render(tree(5000))
    await flush()
    rerender(tree(120_000))
    await flush()
    expect(screen.getByText('no scan · no rate')).toBeInTheDocument()
  })
})

describe('useRecordedTopic', () => {
  it('answers the channel topic of a device from the topics read, else null', () => {
    render(
      <RecordedScanProvider value={value(0)}>
        <TopicProbe deviceId="/camera/image_raw" />
        <TopicProbe deviceId="/nope" />
      </RecordedScanProvider>
    )
    expect(screen.getByText('/camera/image_raw')).toBeInTheDocument()
    expect(screen.getByText('no topic')).toBeInTheDocument()
  })

  it('answers null outside a provider', () => {
    render(<TopicProbe deviceId="/camera/image_raw" />)
    expect(screen.getByText('no topic')).toBeInTheDocument()
  })
})
