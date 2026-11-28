// SOLUSDEV-330 P5-16: what a replayed window knows of the run's video (spec 1.15). Outside a
// provider (the live bench) a camera reads null; inside one it reads its own device's camera rows
// of the visible manifest's `sensors`, in time order, never another device's or a lidar row.
import { renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'
import { describe, expect, it } from 'vitest'
import type { SensorReference } from '../runs/runsApi'
import { RecordedVideoProvider } from './RecordedVideoContext'
import { useRecordedVideo, type RecordedVideoValue } from './recordedVideoPlayback'

const DEVICE = 'usb:BENCH-FIXTURE-CAMERA-0001'

const row = (
  artifactId: string,
  deviceId: string,
  fromAt: string,
  kind: SensorReference['kind'] = 'camera'
): SensorReference => ({
  artifact_id: artifactId,
  timestamp: fromAt,
  kind,
  device_id: deviceId,
  segment: {
    from_at: fromAt,
    to_at: fromAt,
    codec: 'avc1.42E01F',
    producer: 'solus-desktop',
    width: 640,
    height: 360,
    frame_count: 15
  }
})

const SENSORS: SensorReference[] = [
  row('a3', DEVICE, '2026-11-19T14:07:00Z'),
  row('b1', 'usb:OTHER', '2026-11-19T14:05:00Z'),
  row('a1', DEVICE, '2026-11-19T14:05:00Z'),
  row('l1', DEVICE, '2026-11-19T14:05:30Z', 'lidar'),
  row('a2', DEVICE, '2026-11-19T14:06:00Z')
]

const VALUE: RecordedVideoValue = {
  projectId: 'p1',
  runId: 'run-1',
  startedAt: '2026-11-19T14:05:00Z',
  sensors: SENSORS,
  playheadMs: 0
}

const inside = ({ children }: { children: ReactNode }): React.JSX.Element => (
  <RecordedVideoProvider value={VALUE}>{children}</RecordedVideoProvider>
)

describe('useRecordedVideo', () => {
  it('is null outside a provider', () => {
    const { result } = renderHook(() => useRecordedVideo(DEVICE))
    expect(result.current).toBeNull()
  })

  it("answers the device's camera rows in time order and leaves out the rest", () => {
    const { result } = renderHook(() => useRecordedVideo(DEVICE), { wrapper: inside })
    expect(result.current?.map((s) => s.artifact_id)).toEqual(['a1', 'a2', 'a3'])
  })

  it('answers no rows for a device the run holds no video of, and for none', () => {
    const other = renderHook(() => useRecordedVideo('usb:NONE'), { wrapper: inside })
    expect(other.result.current).toEqual([])
    const none = renderHook(() => useRecordedVideo(null), { wrapper: inside })
    expect(none.result.current).toEqual([])
  })

  it('a provider of null reads as no provider', () => {
    const { result } = renderHook(() => useRecordedVideo(DEVICE), {
      wrapper: ({ children }: { children: ReactNode }) => (
        <RecordedVideoProvider value={null}>{children}</RecordedVideoProvider>
      )
    })
    expect(result.current).toBeNull()
  })
})
