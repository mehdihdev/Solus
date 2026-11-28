/**
 * The restart confirm (live-bench.md §8): listening to a board that is already running restarts
 * it, so the person is asked first, naming every board (its headline, else its ref in mono).
 * `Restart and listen` lets the caller retry with `allow_restart`; `Not now` and Escape cancel.
 * Names are React text only.
 */
import { useEffect, useId, useLayoutEffect, useRef } from 'react'
import { Button } from '../../../components/ui/Button'
import { BENCH_COPY } from '../benchCopy.constants'
import './benchAddMenu.css'

export interface BenchRestartConfirmProps {
  /** The device refs the start would restart. */
  boards: readonly string[]
  /** `device_ref` to its headline, where this machine knows one. */
  headlines: ReadonlyMap<string, string>
  onConfirm: () => void
  onCancel: () => void
}

/** Marks where a board's name goes in the copy's sentence, so the sentence stays the copy's. */
const SLOT = '\u0000'

function BoardName({
  board,
  headline
}: {
  board: string
  headline: string | undefined
}): React.JSX.Element {
  if (headline) return <span>{headline}</span>
  return <code className="bench-restart__ref">{board}</code>
}

function RestartBody({
  boards,
  headlines
}: Pick<BenchRestartConfirmProps, 'boards' | 'headlines'>): React.JSX.Element {
  const sentence = BENCH_COPY.restart.body(boards.map((_, i) => `${SLOT}${i}${SLOT}`))
  return (
    <>
      {sentence.split(SLOT).map((piece, i) => {
        if (i % 2 === 0) return piece
        const board = boards[Number(piece)]
        return <BoardName key={i} board={board} headline={headlines.get(board)} />
      })}
    </>
  )
}

export function BenchRestartConfirm({
  boards,
  headlines,
  onConfirm,
  onCancel
}: BenchRestartConfirmProps): React.JSX.Element {
  const titleId = useId()
  const bodyId = useId()
  const actions = useRef<HTMLDivElement>(null)
  useEffect(() => {
    // `Not now` takes the focus: a restart is never the default.
    actions.current?.querySelector<HTMLButtonElement>('button')?.focus()
  }, [])
  const cancel = useRef(onCancel)
  useLayoutEffect(() => {
    cancel.current = onCancel
  })
  useEffect(() => {
    // A key pressed inside the dialog stops at its own handler; this catches Escape once the
    // focus has left it (a click on the body or the scrim).
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === 'Escape') cancel.current()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [])
  const onKeyDown = (event: React.KeyboardEvent): void => {
    if (event.key !== 'Escape') return
    event.stopPropagation()
    onCancel()
  }
  return (
    <div className="bench-restart__scrim">
      <div
        className="bench-restart"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={bodyId}
        onKeyDown={onKeyDown}
      >
        <h2 id={titleId} className="bench-restart__title">
          {BENCH_COPY.restart.title}
        </h2>
        <p id={bodyId} className="bench-restart__body">
          <RestartBody boards={boards} headlines={headlines} />
        </p>
        <div ref={actions} className="bench-restart__actions">
          <Button kind="ghost" size="sm" onClick={onCancel}>
            {BENCH_COPY.restart.cancel}
          </Button>
          <Button kind="primary" size="sm" onClick={onConfirm}>
            {BENCH_COPY.restart.confirm}
          </Button>
        </div>
      </div>
    </div>
  )
}
