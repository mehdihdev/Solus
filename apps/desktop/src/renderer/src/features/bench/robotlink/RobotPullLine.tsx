/**
 * V17, the robot's recording (SOLUSDEV-330 P10, spec 1.12, 1.13 R2 R3, 1.19): under the session
 * line, from the run detail's `recording.robot` that the session view already reads (no poll of
 * its own). The progress while the server pulls, with Cancel (R3); one sentence for a stopped
 * reason; an interrupted pull offered again (R2 resumes from the bytes the server verified);
 * `Filled ...` only once the server said `done` (every segment's digest checked and filed); the
 * line beside the existing `Write it again` when the pull ended after the write-up. Nothing here
 * pulls, cancels or retries by itself: each call is the person's click, once.
 */
import type { JSX } from 'react'
import { Button } from '../../../components/ui/Button'
import type { RunDetail } from '../runs/runsApi'
import { cancelRobotPull, pullRobotRecording } from './robotLinkApi'
import { ROBOT_LINK_COPY } from './robotLinkCopy.constants'
import { robotPullActive, type RobotPull, type RobotPullState } from './robotLinkWire'
import { robotRecordingMb, useRobotAct } from './useRobotRecordings'

const COPY = ROBOT_LINK_COPY.pull
const INTERRUPTED: ReadonlySet<RobotPullState> = new Set(['cancelled', 'failed', 'left'])

type PullAct = 'cancel' | 'pull'

export interface RobotPullLineProps {
  projectId: string
  detail: RunDetail
  /** Reads the run detail again (the view's bounded reread): after the person's act only. */
  onChanged: () => void
}

/** The detail's `recording.robot` as the run decoder checked it; null for a run with none. */
function robotPullOf(detail: RunDetail): RobotPull | null {
  return detail.recording?.robot ?? null
}

/** True when the pull ended (any end state: segments filed before a stop are in the run) after
 *  the write-up was written. */
function afterTheWriteUp(detail: RunDetail, pull: RobotPull): boolean {
  const writeUp = detail.write_up
  if (robotPullActive(pull) || writeUp?.state !== 'written') return false
  return Date.parse(writeUp.generated_at) < Date.parse(pull.updated_at)
}

/** The line's sentences, in order, from the server's words and counts only. */
function pullLines(detail: RunDetail, pull: RobotPull): string[] {
  if (pull.state === 'deleted') return [COPY.deleted] // the person's R4: the copy is gone, alone
  const lines: string[] = []
  if (robotPullActive(pull)) {
    lines.push(COPY.progress(robotRecordingMb(pull.bytes_done), robotRecordingMb(pull.bytes_total)))
  }
  if (pull.stopped_reason !== null) lines.push(COPY.stopped[pull.stopped_reason])
  if (pull.state === 'done' && pull.filled_gaps > 0) {
    lines.push(COPY.filled(pull.filled_gaps, Math.round(pull.filled_ms / 100) / 10))
  }
  if (afterTheWriteUp(detail, pull)) lines.push(COPY.afterWriteUp)
  return lines
}

/** What the person may do: Cancel while pulled, Pull again once interrupted; nothing for a reader
 *  from whom the computer is hidden (`brain_id` null: the server would refuse). */
function actOf(pull: RobotPull): PullAct | null {
  if (pull.brain_id === null) return null
  if (robotPullActive(pull)) return 'cancel'
  return INTERRUPTED.has(pull.state) ? 'pull' : null
}

export function RobotPullLine({
  projectId,
  detail,
  onChanged
}: RobotPullLineProps): JSX.Element | null {
  const action = useRobotAct(onChanged)
  const runId = detail.summary.id
  const pull = robotPullOf(detail)
  if (pull === null) return null
  const lines = pullLines(detail, pull)
  const act = actOf(pull)
  if (lines.length === 0 && act === null) return null
  return (
    <div className="bench-robot-pull">
      {lines.map((line) => (
        <p key={line} className="recorded-session__notes">
          {line}
        </p>
      ))}
      {act !== null && (
        <Button
          disabled={action.busy}
          onClick={() =>
            action.run(() =>
              act === 'cancel'
                ? cancelRobotPull(projectId, runId)
                : pullRobotRecording(projectId, runId)
            )
          }
        >
          {act === 'cancel' ? COPY.cancel : ROBOT_LINK_COPY.leftovers.pull}
        </Button>
      )}
      {action.refusal && <p role="alert">{action.refusal}</p>}
    </div>
  )
}
