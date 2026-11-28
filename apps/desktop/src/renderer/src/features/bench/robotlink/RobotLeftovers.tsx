/**
 * A recording a crash left on a robot computer (SOLUSDEV-330 P10, spec 1.12 "Leftovers", 1.13 R1
 * R2 R4, 1.19; wireflow §15; decision 41, 10.7 "Caps, never auto-delete"). On the live bench, for
 * each session with a connected robot computer: the person's own leftovers (R1 names only theirs)
 * with Pull (R2) and Delete (R4), and the rest counted as the server counted them. Delete asks
 * inline first with the concrete action, and only its own Delete calls R4; Keep calls nothing.
 * Nothing here pulls or deletes by itself. Names from a robot computer are React text only.
 */
import { useMemo, useState, type JSX } from 'react'
import { Button } from '../../../components/ui/Button'
import type { BenchLinkRow } from '../data/benchLinkRows'
import { deleteRobotRecording, pullRobotRecording } from './robotLinkApi'
import { ROBOT_LINK_COPY } from './robotLinkCopy.constants'
import type { RobotRecording, RobotRecordings } from './robotLinkWire'
import {
  robotComputerNames,
  robotLinkSessions,
  robotRecordingDate,
  robotRecordingMb,
  useRobotAct,
  useRobotRecordings
} from './useRobotRecordings'

const COPY = ROBOT_LINK_COPY.leftovers

export interface RobotLeftoversProps {
  projectId: string
  /** The bench's live link rows (`linkRows`): the robot computers and their sessions. */
  rows: readonly BenchLinkRow[]
}

interface LeftoverProps {
  projectId: string
  recording: RobotRecording
  computer: string
  /** Reads the session's R1 again, after the person's Pull or Delete. */
  onChanged: () => void
}

/** The inline question before R4: the concrete action, Delete and Keep. */
function DeleteAsk(props: {
  words: string
  busy: boolean
  onDelete: () => void
  onKeep: () => void
}): JSX.Element {
  return (
    <div role="group">
      <p>{props.words}</p>
      <Button kind="danger" disabled={props.busy} onClick={props.onDelete}>
        {COPY.delete}
      </Button>
      <Button disabled={props.busy} onClick={props.onKeep}>
        {COPY.keep}
      </Button>
    </div>
  )
}

/** One leftover: its line, Pull and Delete (none while the server pulls it), the inline ask. */
function Leftover({ projectId, recording, computer, onChanged }: LeftoverProps): JSX.Element {
  const [asking, setAsking] = useState(false)
  const action = useRobotAct(onChanged)
  const date = robotRecordingDate(recording.started_at)
  const mb = robotRecordingMb(recording.bytes)
  const runId = recording.run_id
  const left = recording.state === 'left'
  return (
    <li>
      <span>{COPY.line(date, computer, mb)}</span>
      {left && !asking && (
        <>
          <Button
            disabled={action.busy}
            onClick={() => action.run(() => pullRobotRecording(projectId, runId))}
          >
            {COPY.pull}
          </Button>
          <Button disabled={action.busy} onClick={() => setAsking(true)}>
            {COPY.delete}
          </Button>
        </>
      )}
      {left && asking && (
        <DeleteAsk
          words={COPY.confirm(date, computer, mb)}
          busy={action.busy}
          onDelete={() => action.run(() => deleteRobotRecording(projectId, runId))}
          onKeep={() => setAsking(false)}
        />
      )}
      {action.refusal && <p role="alert">{action.refusal}</p>}
    </li>
  )
}

interface SessionLeftoversProps {
  projectId: string
  answer: RobotRecordings
  names: ReadonlyMap<string, string>
  /** The session's robot computers, named, for the others line. */
  computers: string
  onChanged: () => void
}

/** One session's answer: the leftovers whose computer is on the bench, then the others' count. */
function SessionLeftovers(props: SessionLeftoversProps): JSX.Element | null {
  const { projectId, answer, names, computers, onChanged } = props
  const named = answer.recordings.filter((recording) => names.has(recording.brain_id))
  if (named.length === 0 && answer.others === 0) return null
  return (
    <>
      {named.length > 0 && (
        <ul>
          {named.map((recording) => (
            <Leftover
              key={`${recording.brain_id}:${recording.run_id}`}
              projectId={projectId}
              recording={recording}
              computer={names.get(recording.brain_id) ?? ''}
              onChanged={onChanged}
            />
          ))}
        </ul>
      )}
      {answer.others > 0 && (
        <p>{COPY.others(answer.others, robotRecordingMb(answer.others_bytes), computers)}</p>
      )}
    </>
  )
}

/** The session's robot computers' names, in their order, for the others line. */
const computersOf = (rows: readonly BenchLinkRow[], sessionId: string): string =>
  [...robotComputerNames(rows.filter((row) => row.sessionId === sessionId)).values()].join(', ')

export function RobotLeftovers({ projectId, rows }: RobotLeftoversProps): JSX.Element | null {
  const sessionIds = useMemo(() => robotLinkSessions(rows), [rows])
  const names = useMemo(() => robotComputerNames(rows), [rows])
  const { bySession, reread } = useRobotRecordings(projectId, sessionIds)
  const answered = sessionIds.filter((id) => bySession.has(id))
  if (answered.length === 0) return null
  return (
    <div className="bench-robot-leftovers">
      {answered.map((sessionId) => (
        <SessionLeftovers
          key={sessionId}
          projectId={projectId}
          answer={bySession.get(sessionId) as RobotRecordings}
          names={names}
          computers={computersOf(rows, sessionId)}
          onChanged={() => reread(sessionId)}
        />
      ))}
    </div>
  )
}
