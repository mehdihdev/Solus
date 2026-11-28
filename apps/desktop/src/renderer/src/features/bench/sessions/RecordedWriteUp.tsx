/**
 * What SOL wrote about the session (spec 1.15 V5, 1.10; live-bench.md §11a). `RecordedWriteUp` is
 * the What happened block: its lines, `written by SOL` only for a model-made write-up, `SOL is
 * writing this.` while the write-up is written, `SOL could not write this.` with `Write it again`,
 * and the trimmed line. `RecordedWriteUpBlocks` is the comparison (headed `ONLY BECAUSE AN EARLIER
 * SESSION EXISTS`), What changed (behind `Show what changed`) and What to try next, each only when
 * the write-up has it. No line writes a time: a line's time is the one the server attached,
 * counted from `started_at`. Every line is React text.
 */
import { useState, type JSX } from 'react'
import { Button } from '../../../components/ui/Button'
import { BENCH_COPY } from '../benchCopy.constants'
import type { RunWriteUp, WriteUpLine } from '../runs/runsApi'
import { LIST_STYLE, sessionTimeWords } from './recordedFindingOrder'
import type { WriteUpPhase } from './useRecordedSession'
import './recordedSession.css'

export interface RecordedWriteUpProps {
  writeUp: RunWriteUp | null | undefined
  phase: WriteUpPhase
  regenerating: boolean
  /** Whether this session's write-up can be written (a stopped recording of the bench). */
  canWrite: boolean
  /** The last `Write it again` failed: a written write-up keeps its lines and says so. */
  regenerateFailed?: boolean
  spanMs: number
  onWriteAgain: () => void
}

interface WriteUpLinesProps {
  lines: readonly WriteUpLine[]
  spanMs: number
}

function WriteUpLines({ lines, spanMs }: WriteUpLinesProps): JSX.Element {
  return (
    <ul style={LIST_STYLE}>
      {lines.map((line, i) => (
        <li key={i}>
          {line.from_ms !== null && (
            <>
              <span className="recorded-session__time">
                {sessionTimeWords(line.from_ms, line.to_ms, spanMs)}
              </span>{' '}
            </>
          )}
          {line.text}
        </li>
      ))}
    </ul>
  )
}

interface WriteAgainProps {
  regenerating: boolean
  onWriteAgain: () => void
}

function WriteAgain({ regenerating, onWriteAgain }: WriteAgainProps): JSX.Element {
  return (
    <Button disabled={regenerating} onClick={onWriteAgain}>
      {BENCH_COPY.session.writeAgain}
    </Button>
  )
}

function WhatHappenedBody(props: RecordedWriteUpProps): JSX.Element | null {
  const { writeUp, phase, spanMs } = props
  if (phase === 'writing') return <p role="status">{BENCH_COPY.session.writing}</p>
  // Only a recorded session of the bench is written up, so only it offers `Write it again`: under
  // a written one too, where the recorder's replaces the stored write-up and a teammate's is an
  // unstored copy in their own SOL mode.
  const again = props.canWrite && (
    <WriteAgain regenerating={props.regenerating} onWriteAgain={props.onWriteAgain} />
  )
  if (phase === 'failed')
    return (
      <>
        <p role="alert">{BENCH_COPY.session.writeFailed}</p>
        {again}
      </>
    )
  if (phase === 'none' || !writeUp) return again || null
  return (
    <>
      <WriteUpLines lines={writeUp.blocks.what_happened} spanMs={spanMs} />
      {writeUp.trimmed && <p className="recorded-session__sub">{BENCH_COPY.session.trimmed}</p>}
      {props.regenerateFailed && <p role="alert">{BENCH_COPY.session.writeFailed}</p>}
      {again}
    </>
  )
}

/** The What happened block. */
export function RecordedWriteUp(props: RecordedWriteUpProps): JSX.Element {
  const madeBySol = props.phase === 'written' && props.writeUp?.model_made === true
  return (
    <section className="recorded-session__block" aria-label={BENCH_COPY.session.whatHappened}>
      <h3 className="recorded-session__title">
        {BENCH_COPY.session.whatHappened}
        {madeBySol && (
          <>
            {' · '}
            <span className="recorded-session__sub">{BENCH_COPY.session.writtenBySol}</span>
          </>
        )}
      </h3>
      <WhatHappenedBody {...props} />
    </section>
  )
}

function WhatChanged({ lines, spanMs }: WriteUpLinesProps): JSX.Element {
  const [shown, setShown] = useState(false)
  return (
    <section className="recorded-session__block" aria-label={BENCH_COPY.session.whatChanged}>
      <h3 className="recorded-session__title">{BENCH_COPY.session.whatChanged}</h3>
      <Button aria-expanded={shown} onClick={() => setShown((was) => !was)}>
        {BENCH_COPY.session.showWhatChanged}
      </Button>
      {shown && <WriteUpLines lines={lines} spanMs={spanMs} />}
    </section>
  )
}

export interface RecordedWriteUpBlocksProps {
  writeUp: RunWriteUp | null | undefined
  phase: WriteUpPhase
  spanMs: number
}

const present = (lines: readonly WriteUpLine[] | null): lines is readonly WriteUpLine[] =>
  lines !== null && lines.length > 0

/** The comparison, What changed and What to try next, each only when the write-up has it. */
export function RecordedWriteUpBlocks(props: RecordedWriteUpBlocksProps): JSX.Element | null {
  const { writeUp, phase, spanMs } = props
  if (phase !== 'written' || !writeUp) return null
  const { comparison, what_changed, try_next } = writeUp.blocks
  return (
    <>
      {present(comparison) && (
        <section className="recorded-session__block" aria-label={BENCH_COPY.session.onlyBecause}>
          <span className="recorded-session__heading">{BENCH_COPY.session.onlyBecause}</span>
          <WriteUpLines lines={comparison} spanMs={spanMs} />
        </section>
      )}
      {present(what_changed) && <WhatChanged lines={what_changed} spanMs={spanMs} />}
      {present(try_next) && (
        <section className="recorded-session__block" aria-label={BENCH_COPY.session.tryNext}>
          <h3 className="recorded-session__title">{BENCH_COPY.session.tryNext}</h3>
          <WriteUpLines lines={try_next} spanMs={spanMs} />
        </section>
      )}
    </>
  )
}
