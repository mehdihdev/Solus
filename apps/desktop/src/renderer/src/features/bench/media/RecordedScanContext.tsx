/**
 * The provider of what a replayed lidar window knows of the run's scans (SOLUSDEV-330 P6; spec
 * 1.15 "The scans route"). The session view's replay provides the run's id, `summary.started_at`,
 * the visible manifest's `sensors`, the playhead and the converted recording's channels (its
 * topics read); outside it (the live bench) every lidar reads null. The hooks that read it are in
 * `recordedScanPlayback`.
 */
import type { JSX, ReactNode } from 'react'
import { RecordedScanContext, type RecordedScanValue } from './recordedScanPlayback'

export function RecordedScanProvider({
  value,
  children
}: {
  value: RecordedScanValue | null
  children: ReactNode
}): JSX.Element {
  return <RecordedScanContext.Provider value={value}>{children}</RecordedScanContext.Provider>
}
