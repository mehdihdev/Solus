// SOLUSDEV-330 P5 (spec 1.15 RV1): what a replayed window knows of the run's video, apart from the
// provider component (a component file exports components only). Outside a provider every camera
// reads null and plays nothing; inside, a device's camera rows come in time order.
import { renderHook } from '@testing-library/react'
import { createElement, createRef, type ReactNode } from 'react'
import { describe, expect, it } from 'vitest'
import type { SensorReference } from '../runs/runsApi'
import {
  RECORDED_AHEAD_MS,
  RecordedVideoContext,
  useRecordedPlayback,
  useRecordedVideo,
  type RecordedVideoValue
} from './recordedVideoPlayback'

const RVP_STARTED = '2026-11-20T10:00:00.000Z'

const rvpRow = (
  id: string,
  device: string,
  at: string,
  kind: 'camera' | 'lidar'
): SensorReference =>
  ({ artifact_id: id, timestamp: at, kind, device_id: device, segment: null }) as SensorReference

const rvpValue: RecordedVideoValue = {
  projectId: 'p1',
  runId: 'r1',
  startedAt: RVP_STARTED,
  sensors: [
    rvpRow('late', 'cam', '2026-11-20T10:00:09.000Z', 'camera'),
    rvpRow('lidar', 'cam', '2026-11-20T10:00:01.000Z', 'lidar'),
    rvpRow('early', 'cam', '2026-11-20T10:00:02.000Z', 'camera'),
    rvpRow('other', 'cam-2', '2026-11-20T10:00:03.000Z', 'camera')
  ],
  playheadMs: 0
}

const rvpInside = ({ children }: { children: ReactNode }): ReactNode =>
  createElement(RecordedVideoContext.Provider, { value: rvpValue }, children)

describe('recordedVideoPlayback', () => {
  it('reads one read ahead as 2 s', () => {
    expect(RECORDED_AHEAD_MS).toBe(2000)
  })

  it('reads null and plays nothing outside a provider', () => {
    expect(renderHook(() => useRecordedVideo('cam')).result.current).toBeNull()
    const canvas = createRef<HTMLCanvasElement>()
    expect(renderHook(() => useRecordedPlayback('cam', canvas)).result.current).toEqual({
      failed: false
    })
  })

  it("lists a device's own camera rows in time order inside a provider", () => {
    const { result } = renderHook(() => useRecordedVideo('cam'), { wrapper: rvpInside })
    expect(result.current?.map((row) => row.artifact_id)).toEqual(['early', 'late'])
  })
})
