/**
 * The shell's camera host (SOLUSDEV-330 P5B-08; spec 1.5, decision 32; workspace-navigation.md
 * "The camera host is the shell's"). Mounted once by the app shell outside the screen switch, it
 * runs `CameraStreamHost` from what the bench screen fed `cameraHostStore`, so a camera's capture
 * outlives the Live Bench page while its session records. Off the page only the kept cameras run,
 * and the away watch releases them. A feed of another project, account or sign-in draws nothing
 * and is cleared. It draws no DOM of its own; a render error inside it is reported and draws
 * nothing (a silent boundary of the bench's own, keyed by the feed's generation and reset by the
 * bench's next visit), and the cameras it took away close as a fault (`markFaulted`).
 * `useCameraOnAwayTitle` (in `cameraAwayTitle`) is the rail's sign.
 */
import { useEffect, useMemo, type JSX } from 'react'
import {
  useWorkspaceSessionGeneration,
  workspaceSessionGeneration
} from '../../graph/workspaceSession'
import { useAwayRecordingWatch } from './awayRecordingWatch'
import { CameraHostBoundary } from './CameraHostBoundary'
import { releaseCloseOf, useCameraHostStore } from './cameraHostStore'
import { CameraStreamHost } from './CameraStreamHost'
import type { useCameraStream } from './useCameraStream'

export interface ShellCameraHostProps {
  /** The stream hook (tests inject one). */
  useStream?: typeof useCameraStream
  /** The away read of the session list (tests inject one). */
  read?: Parameters<typeof useAwayRecordingWatch>[0]
}

/**
 * A feed of an older generation is cleared. The check reads the store when the effect runs, not
 * this render's values: on a project change the new bench may have fed already (spec 1.5).
 */
function useSchStaleReset(generation: number): void {
  useEffect(() => {
    const { feed, reset } = useCameraHostStore.getState()
    if (feed !== null && feed.generation !== workspaceSessionGeneration()) reset()
  }, [generation])
}

function SchHost({ useStream, read }: ShellCameraHostProps): JSX.Element | null {
  const generation = useWorkspaceSessionGeneration()
  useSchStaleReset(generation)
  useAwayRecordingWatch(read)
  const feed = useCameraHostStore((state) => state.feed)
  const onPage = useCameraHostStore((state) => state.onPage)
  const kept = useCameraHostStore((state) => state.kept)
  const visit = useCameraHostStore((state) => state.visit)
  const keptAway = useMemo(() => (onPage ? null : new Set(kept.keys())), [onPage, kept])
  if (feed === null || feed.generation !== generation) return null
  return (
    <CameraStreamHost
      projectId={feed.projectId}
      parts={feed.parts}
      cameraSessions={feed.cameraSessions}
      sessionsRead={feed.sessionsRead}
      email={feed.email}
      keptAway={keptAway}
      visit={visit}
      closeReasonOf={releaseCloseOf}
      onFault={markOneFaulted}
      useStream={useStream}
    />
  )
}

const markOneFaulted = (partId: string): void => useCameraHostStore.getState().markFaulted([partId])

/**
 * A render error in the host itself takes away every runner under it: the fed camera parts on
 * the page, the kept ones off it. None of that is the person's act or a recording's end, so each
 * closes as a capture that ended, as a runner its own boundary took away does (R6 ruling 6).
 */
function markHostFaulted(): void {
  const { feed, kept, markFaulted } = useCameraHostStore.getState()
  markFaulted([...(feed?.parts ?? []).map((part) => part.partId), ...kept.keys()])
}

export function ShellCameraHost(props: ShellCameraHostProps): JSX.Element {
  // Keyed by the feed's generation: after a render error, another project, account or sign-in
  // starts clean (round 1, R2 ruling 3); a later visit clears a caught error without remounting a
  // healthy host (round 2, R4 ruling 5). Each runner has its own boundary as well.
  const fedGeneration = useCameraHostStore((state) => state.feed?.generation ?? null)
  const visit = useCameraHostStore((state) => state.visit)
  return (
    <CameraHostBoundary key={String(fedGeneration)} resetKey={visit} onCaught={markHostFaulted}>
      <SchHost {...props} />
    </CameraHostBoundary>
  )
}
