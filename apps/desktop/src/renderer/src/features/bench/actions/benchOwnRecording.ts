/**
 * This screen's own recording laid over a session list (live-bench.md §7, §9; ruling H1.3). The
 * header's start answers before any read of the list shows it, and a stale list (decision 35)
 * may be a read from before the start: the take-off asks from the list with the start laid over.
 */
import type { BenchSession } from '../../../lib/api/resources'

/** The header's own start while it stands in for a list that does not show it, with the
 *  sessions its start posted (`useBenchRecording`'s `own`). */
export interface OwnRecording {
  runId: string
  startedAt: string
  sessionIds: readonly string[]
}

/**
 * The list with the header's own start laid over it: a row its start posted, not ended and naming
 * no recording, names it. A row that names a recording is never changed. With nothing to lay over
 * it returns `sessions` itself. Pure.
 */
export function withOwnRecording(
  sessions: readonly BenchSession[] | null,
  own: OwnRecording | null
): readonly BenchSession[] | null {
  if (own === null || sessions === null) return sessions
  const covered = new Set(own.sessionIds)
  const recording = { run_id: own.runId, started_at: own.startedAt }
  const laid = sessions.map((session) =>
    covered.has(session.id) && session.status !== 'ended' && !session.recording
      ? { ...session, recording }
      : session
  )
  return laid.some((session, index) => session !== sessions[index]) ? laid : sessions
}
