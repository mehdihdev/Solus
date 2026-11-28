/**
 * The bench screen's feed of the shell's camera host (SOLUSDEV-330 P5B-08; spec 1.5, decision
 * 32). While the bench is shown and its parts are known it hands `cameraHostStore` its camera
 * parts, each part's own session from what is known now (`known`), whether the list itself was
 * read, the sessions the shown list (the last good read) has recording, and this screen's own
 * Record. Both the feed and the leave run in layout effects, so a window and its runner's entry
 * land in the same frame. Unmounting (leaving the page, or another project) leaves the bench:
 * the store keeps only the cameras whose session records, and nothing for a stale feed.
 */
import { useLayoutEffect, useMemo } from 'react'
import type { BenchSession } from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import { useWorkspaceSessionGeneration } from '../../graph/workspaceSession'
import type { BenchPart } from '../benchScreen.types'
import { cameraSessionsOf, recordingSessionsOf } from '../data/benchStreams'
import { useCameraHostStore } from './cameraHostStore'

export interface BenchCameraFeedInput {
  projectId: string
  /** The bench's parts are known (no window model pending, no unread part views). */
  ready: boolean
  /** The parts on the bench; only the camera parts are fed. */
  parts: readonly BenchPart[]
  /** What is known now (the overlay's `known`): each camera part's own session. */
  known: readonly BenchSession[] | null
  /** The list shown (the last good read, with this screen's entries over it). */
  sessions: readonly BenchSession[] | null
  /** The overlay's `read`: the list itself was read and is fresh. */
  sessionsRead: boolean
  /** This screen's own Record is on. */
  benchRecording: boolean
}

export function useBenchCameraFeed(input: BenchCameraFeedInput): void {
  const { projectId, ready, parts, known, sessions, sessionsRead, benchRecording } = input
  const email = useAuthStore((state) => state.user?.email ?? null)
  const generation = useWorkspaceSessionGeneration()
  const cameras = useMemo(() => parts.filter((part) => part.kind === 'camera'), [parts])
  const cameraSessions = useMemo(() => cameraSessionsOf(known), [known])
  const recordingSessions = useMemo(() => recordingSessionsOf(sessions), [sessions])
  useLayoutEffect(() => {
    if (!ready) return
    useCameraHostStore.getState().feedFromBench({
      generation,
      projectId,
      email,
      parts: cameras,
      cameraSessions,
      sessionsRead,
      recordingSessions,
      benchRecording
    })
  }, [
    ready,
    generation,
    projectId,
    email,
    cameras,
    cameraSessions,
    sessionsRead,
    recordingSessions,
    benchRecording
  ])
  useLayoutEffect(() => () => useCameraHostStore.getState().leaveBench(), [])
}
