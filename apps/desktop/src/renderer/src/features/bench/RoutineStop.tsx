// SOLUSDEV-326 P8-T11: the Stop on the Live Bench session header, shown only while the open card
// is a running routine row (docs/wireflows/hardware-onboarding.md, "The Live Bench Stop"). It
// posts the same reject as the card's own Stop. It never approves and never takes focus itself.
import { useEffect, useState } from 'react'
import { decideSolConfirmation } from '../../lib/api/resources'
import { useOpenCard } from '../hardware/useOpenCard'
import { useStepStatus } from '../hardware/useStepStatus'

const ROUTINE_TOOL = 'hardware.routine_running'
/** A routine is approved on the Hardware page, and nothing live says so: while this bench has a
 *  robot the open card is read this often, and the running row's status as often again. */
const FAST_MS = 500
const OPEN_READ_MS = 1000

interface Props {
  projectId: string
  /** The robots this bench's sessions observe. The running row's status names the robot it
   *  moves; a routine of another robot never shows here. */
  robotIds: readonly string[]
}

type Status = ReturnType<typeof useStepStatus>

// Shown as soon as the row is open (ADR-043: Stop always lands); the first status poll can only
// hide it (another robot, or already ended).
function isVisible(robotIds: readonly string[], status: Status): boolean {
  if (robotIds.length === 0) return false
  if (status === null) return true
  return !status.ok && status.robot_id !== undefined && robotIds.includes(status.robot_id)
}

export function RoutineStop({ projectId, robotIds }: Props): React.JSX.Element | null {
  const { open, reload } = useOpenCard(projectId)
  const [stopping, setStopping] = useState(false)
  const [failed, setFailed] = useState(false)
  const row = open?.tool === ROUTINE_TOOL ? open : null
  // ponytail: one cheap read a second while a robot is observed; a push signal would replace it.
  const watching = robotIds.length > 0
  useEffect(() => {
    if (!watching) return
    const timer = setInterval(() => {
      if (document.visibilityState === 'visible') reload()
    }, OPEN_READ_MS)
    return () => clearInterval(timer)
  }, [watching, reload])
  const status = useStepStatus(projectId, row ? row.confirmation_id : null, FAST_MS)
  if (row === null || !isVisible(robotIds, status)) return null

  const id = row.confirmation_id

  async function stop(): Promise<void> {
    if (stopping) return
    setStopping(true)
    try {
      await decideSolConfirmation(projectId, id, 'reject')
      setFailed(false)
    } catch {
      setFailed(true)
    } finally {
      setStopping(false)
      reload()
    }
  }

  return (
    <>
      <button
        type="button"
        className="bench-text-button"
        disabled={stopping}
        onClick={() => void stop()}
      >
        Stop
      </button>
      <span role="alert" aria-live="assertive">
        {failed ? 'Stop did not reach Solus: press it again, or use the Hardware page.' : null}
      </span>
    </>
  )
}
