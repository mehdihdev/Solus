// SOLUSDEV-330 P6 (spec 1.15 "The scans route"): what a replayed lidar window knows of the run's
// scans, apart from the provider component (a component file exports components only). Outside a
// provider every lidar reads null; inside, a device's topic comes from the topics read.
import { renderHook } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { describe, expect, it } from 'vitest'
import type { RecordingChannel } from '../recordings/recordingApi'
import {
  RecordedScanContext,
  useRecordedScan,
  useRecordedTopic,
  type RecordedScanValue
} from './recordedScanPlayback'

const rspValue: RecordedScanValue = {
  projectId: 'p1',
  runId: 'r1',
  startedAt: '2026-11-20T10:00:00.000Z',
  sensors: [],
  playheadMs: 0,
  channels: [{ deviceId: 'lidar-1', topic: '/scan' } as RecordingChannel]
}

const rspInside = ({ children }: { children: ReactNode }): ReactNode =>
  createElement(RecordedScanContext.Provider, { value: rspValue }, children)

describe('recordedScanPlayback', () => {
  it('reads null outside a provider', () => {
    expect(renderHook(() => useRecordedTopic('lidar-1')).result.current).toBeNull()
    expect(renderHook(() => useRecordedScan('lidar-1')).result.current).toBeNull()
  })

  it("reads a device's topic inside a provider, and null for a device it does not list", () => {
    const topic = (device: string): string | null =>
      renderHook(() => useRecordedTopic(device), { wrapper: rspInside }).result.current
    expect(topic('lidar-1')).toBe('/scan')
    expect(topic('lidar-2')).toBeNull()
  })

  it('reads null for a device the run holds no lidar segment of', () => {
    const { result } = renderHook(() => useRecordedScan('lidar-1'), { wrapper: rspInside })
    expect(result.current).toBeNull()
  })
})
