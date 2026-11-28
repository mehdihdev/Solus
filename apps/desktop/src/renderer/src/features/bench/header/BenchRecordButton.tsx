/**
 * The header's Record button (live-bench.md §3, §14). `Record` (a red dot) starts a recording;
 * while one runs it reads `REC 00:42` (`REC 1:02:07` past an hour) in a `role="timer"`, is pressed,
 * and a click stops it. When nothing can be recorded it stays focusable but `aria-disabled`, does
 * nothing, and is described by the helper line shown on hover and focus.
 */
import { useEffect, useId, useState } from 'react'
import { Icons } from '../../../components/ui/icons.constants'
import { BENCH_COPY } from '../benchCopy.constants'
import './benchHeader.css'

export interface BenchRecordButtonProps {
  /** The running recording's `started_at`, else null. */
  startedAt: string | null
  /** Every session holding the recording is dead: it counts nothing; `Stop` files it. */
  stalled?: boolean
  /** Some part on the bench streams from this computer. */
  canRecord: boolean
  onStart: () => void
  onStop: () => void
}

const TICK_MS = 1000
const MS_PER_SECOND = 1000

/** Seconds since `startedAt`, ticking once a second while it is set. */
function useElapsedSeconds(startedAt: string | null): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (startedAt === null) return
    const timer = window.setInterval(() => setNow(Date.now()), TICK_MS)
    return () => window.clearInterval(timer)
  }, [startedAt])
  if (startedAt === null) return 0
  const since = Date.parse(startedAt)
  return Number.isFinite(since) ? Math.max(0, (now - since) / MS_PER_SECOND) : 0
}

function brLabel(recording: boolean, stalled: boolean, seconds: number): React.ReactNode {
  if (!recording) return BENCH_COPY.record.idle
  if (stalled) return BENCH_COPY.record.stop
  return <span role="timer">{BENCH_COPY.record.timer(seconds)}</span>
}

export function BenchRecordButton({
  startedAt,
  stalled = false,
  canRecord,
  onStart,
  onStop
}: BenchRecordButtonProps): React.JSX.Element {
  const whyId = useId()
  const recording = startedAt !== null
  const isStalled = recording && stalled
  const seconds = useElapsedSeconds(isStalled ? null : startedAt)
  const refused = !recording && !canRecord
  const described = refused || isStalled
  const onClick = (): void => {
    if (recording) onStop()
    else if (!refused) onStart()
  }
  return (
    <span className="bench-record">
      <button
        type="button"
        className="bench-record__button"
        aria-pressed={recording}
        aria-disabled={refused ? true : undefined}
        aria-describedby={described ? whyId : undefined}
        onClick={onClick}
      >
        <Icons.record size={12} className="bench-record__dot" />
        {brLabel(recording, isStalled, seconds)}
      </button>
      {described && (
        <span id={whyId} className="bench-record__why">
          {isStalled ? BENCH_COPY.record.stalled : BENCH_COPY.record.why}
        </span>
      )}
    </span>
  )
}
