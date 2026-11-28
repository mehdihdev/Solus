/**
 * The provider of what a replayed window knows of the run's video (SOLUSDEV-330 P5, spec 1.15
 * RV1). The session view's replay provides the run's id, `summary.started_at`, the visible
 * manifest's `sensors` and the playhead; outside it (the live bench) every camera reads null. The
 * hooks that read it and play the video are in `recordedVideoPlayback`.
 */
import type { JSX, ReactNode } from 'react'
import { RecordedVideoContext, type RecordedVideoValue } from './recordedVideoPlayback'

export function RecordedVideoProvider({
  value,
  children
}: {
  value: RecordedVideoValue | null
  children: ReactNode
}): JSX.Element {
  return <RecordedVideoContext.Provider value={value}>{children}</RecordedVideoContext.Provider>
}
