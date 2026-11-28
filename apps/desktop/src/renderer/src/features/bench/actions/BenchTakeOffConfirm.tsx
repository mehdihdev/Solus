/**
 * The take-off confirm (live-bench.md §9): taking a connection that is being recorded off the
 * bench stops it, so the person is asked first; when it is the recording's last connection the
 * dialog says the recording stops too. A recorded camera whose session goes on says that its
 * video stops instead. `Take it off` goes on; `Keep it` and Escape change nothing. The name is
 * React text only. It wears the restart confirm's dialog look.
 */
import { useEffect, useId, useLayoutEffect, useRef } from 'react'
import { Button } from '../../../components/ui/Button'
import { BENCH_COPY } from '../benchCopy.constants'
import '../addmenu/benchAddMenu.css'

export interface BenchTakeOffConfirmProps {
  /** What is being taken off: a part, a robot, or the parts picked. */
  name: string
  /** It is the recording's last connection: the recording stops too. */
  last: boolean
  /** Only a recorded camera's video stops (its session goes on). */
  video?: boolean
  onConfirm: () => void
  onKeep: () => void
}

export function BenchTakeOffConfirm({
  name,
  last,
  video = false,
  onConfirm,
  onKeep
}: BenchTakeOffConfirmProps): React.JSX.Element {
  const bodyId = useId()
  const lastId = useId()
  const actions = useRef<HTMLDivElement>(null)
  useEffect(() => {
    // `Keep it` takes the focus: stopping a recorded connection is never the default.
    actions.current?.querySelector<HTMLButtonElement>('button')?.focus()
  }, [])
  const keep = useRef(onKeep)
  useLayoutEffect(() => {
    keep.current = onKeep
  })
  useEffect(() => {
    // A key pressed inside the dialog stops at its own handler; this catches Escape once the
    // focus has left it (a click on the body or the scrim).
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === 'Escape') keep.current()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [])
  const onKeyDown = (event: React.KeyboardEvent): void => {
    if (event.key !== 'Escape') return
    event.stopPropagation()
    onKeep()
  }
  return (
    <div className="bench-restart__scrim">
      <div
        className="bench-restart"
        role="dialog"
        aria-modal="true"
        aria-labelledby={bodyId}
        aria-describedby={last ? lastId : undefined}
        onKeyDown={onKeyDown}
      >
        <p className="bench-restart__body">
          <span id={bodyId}>
            {video ? BENCH_COPY.takeOff.cameraRecorded(name) : BENCH_COPY.takeOff.body(name)}
          </span>
          {last && <> </>}
          {last && <span id={lastId}>{BENCH_COPY.takeOff.last}</span>}
        </p>
        <div ref={actions} className="bench-restart__actions">
          <Button kind="ghost" size="sm" onClick={onKeep}>
            {BENCH_COPY.takeOff.cancel}
          </Button>
          <Button kind="primary" size="sm" onClick={onConfirm}>
            {BENCH_COPY.takeOff.confirm}
          </Button>
        </div>
      </div>
    </div>
  )
}
