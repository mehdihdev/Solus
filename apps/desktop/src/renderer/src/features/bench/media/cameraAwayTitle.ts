/**
 * The rail's sign while a kept camera runs off the Live Bench page (SOLUSDEV-330 P5B-08; spec 1.5;
 * workspace-navigation.md "The camera host is the shell's"). The shell's camera host keeps the
 * cameras; this hook only counts them for the rail.
 */
import { useWorkspaceSessionGeneration } from '../../graph/workspaceSession'
import { BENCH_COPY } from '../benchCopy.constants'
import { countKeptOn, useCameraHostStore, type CameraHostState } from './cameraHostStore'
import { useCameraStreamStore } from './cameraStreamStore'

const CAT_NOTHING_KEPT: ReadonlyMap<string, string> = new Map()

/** The cameras kept off the page under a current feed; none on the page or for a stale feed. */
const catKeptAwayOf = (state: CameraHostState, generation: number): ReadonlyMap<string, string> =>
  !state.onPage && state.feed?.generation === generation ? state.kept : CAT_NOTHING_KEPT

/**
 * The rail's Live Bench words while a kept camera is opening or live and the bench does not show
 * it (another page, or the bench before it fed): `BENCH_COPY.camera.onAway(n)`; else null.
 */
export function useCameraOnAwayTitle(): string | null {
  const generation = useWorkspaceSessionGeneration()
  const kept = useCameraHostStore((state) => catKeptAwayOf(state, generation))
  const count = useCameraStreamStore((state) => countKeptOn(kept, state.entries))
  return count > 0 ? BENCH_COPY.camera.onAway(count) : null
}
