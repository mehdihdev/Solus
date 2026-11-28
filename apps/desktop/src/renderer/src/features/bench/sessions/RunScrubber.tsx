/**
 * The replay scrubber of a converted recording (SOLUSDEV-330 P6; live-bench.md §11a V14), span 6
 * under the windows: a round play button, `Replay · 1x speed`, the legend, a 3 px track whose
 * 12 px thumb is the playhead, an F mark at each finding's first occurrence, and the playhead and
 * the recording's length. The track is a `role="slider"`: a click or a drag seeks, the arrow keys
 * step 1 s, Page Up / Page Down 10 s, Home and End go to the ends. It draws what it is given and
 * moves the session view's one playhead through `onSeek`, so it drives every window.
 */
import { useEffect, useId, useRef, type JSX, type KeyboardEvent, type PointerEvent } from 'react'
import { BENCH_COPY } from '../benchCopy.constants'
import { FindingTag } from '../findings/FindingTag'
import type { RecordedTimelineTag } from './RecordedTimeline'
import { formatSessionClock } from './recordedSessionModel'

export interface RunScrubberProps {
  /** The recording's length, ms. */
  spanMs: number
  /** The session view's playhead, ms from `summary.started_at`. */
  playheadMs: number
  playing: boolean
  /** The F marks: each finding's first occurrence. */
  marks: readonly RecordedTimelineTag[]
  onPlay: () => void
  onPause: () => void
  onSeek: (ms: number) => void
  onJump: (findingId: string) => void
}

const SCRUB_STEP_MS = 1000
const SCRUB_PAGE_MS = 10_000
const PERCENT = 100
const END_EVENTS = ['pointerup', 'pointercancel', 'blur'] as const

const COPY = BENCH_COPY.recording.scrubber

/** `02:14`: the session clock without its tenths. */
const scrubberClock = (ms: number): string => formatSessionClock(ms).replace(/\.\d$/, '')

const clamp = (ms: number, spanMs: number): number => Math.min(spanMs, Math.max(0, ms))

const pct = (ms: number, spanMs: number): string =>
  `${spanMs > 0 ? (clamp(ms, spanMs) / spanMs) * PERCENT : 0}%`

/** Where a key moves the playhead to; null for a key the slider does not take. */
function keyTarget(key: string, playheadMs: number, spanMs: number): number | null {
  const steps: Partial<Record<string, number>> = {
    ArrowRight: SCRUB_STEP_MS,
    ArrowUp: SCRUB_STEP_MS,
    ArrowLeft: -SCRUB_STEP_MS,
    ArrowDown: -SCRUB_STEP_MS,
    PageUp: SCRUB_PAGE_MS,
    PageDown: -SCRUB_PAGE_MS
  }
  if (key === 'Home') return 0
  if (key === 'End') return spanMs
  const step = steps[key]
  return step === undefined ? null : clamp(playheadMs + step, spanMs)
}

/** The ms under a pointer at `clientX` on `track`. */
function msAt(track: HTMLElement, clientX: number, spanMs: number): number {
  const { left, width } = track.getBoundingClientRect()
  if (width <= 0) return 0
  return Math.round(clamp(((clientX - left) / width) * spanMs, spanMs))
}

/** A click seeks; a drag follows the pointer until it is let go (listeners on the window). */
function useTrackDrag(spanMs: number, onSeek: (ms: number) => void) {
  const endDrag = useRef<(() => void) | null>(null)
  useEffect(() => () => endDrag.current?.(), [])
  return (event: PointerEvent<HTMLDivElement>): void => {
    if (event.button !== 0) return
    event.preventDefault()
    endDrag.current?.()
    const track = event.currentTarget
    track.focus()
    onSeek(msAt(track, event.clientX, spanMs))
    const onMove = (move: globalThis.PointerEvent): void =>
      onSeek(msAt(track, move.clientX, spanMs))
    const end = (): void => {
      window.removeEventListener('pointermove', onMove)
      for (const type of END_EVENTS) window.removeEventListener(type, end)
      endDrag.current = null
    }
    window.addEventListener('pointermove', onMove)
    for (const type of END_EVENTS) window.addEventListener(type, end)
    endDrag.current = end
  }
}

interface MarksProps {
  marks: readonly RecordedTimelineTag[]
  spanMs: number
  onJump: (findingId: string) => void
}

/** The F marks over the track, outside the slider so each tag is its own button. */
function ScrubberMarks({ marks, spanMs, onJump }: MarksProps): JSX.Element {
  return (
    <>
      {marks.map((mark) => (
        <span
          key={mark.findingId}
          className="run-scrubber__mark"
          style={{ left: pct(mark.fromMs, spanMs) }}
        >
          <FindingTag findingId={mark.findingId} onJump={onJump} />
        </span>
      ))}
    </>
  )
}

export function RunScrubber(props: RunScrubberProps): JSX.Element {
  const { spanMs, playheadMs, playing, marks, onSeek } = props
  const labelId = useId()
  const onPointerDown = useTrackDrag(spanMs, onSeek)
  const at = COPY.at(scrubberClock(playheadMs), scrubberClock(spanMs))
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>): void => {
    const target = keyTarget(event.key, playheadMs, spanMs)
    if (target === null) return
    event.preventDefault()
    onSeek(target)
  }
  return (
    <div className="run-scrubber" role="group" aria-labelledby={labelId}>
      <div className="run-scrubber__head">
        <button
          type="button"
          className="run-scrubber__play"
          aria-labelledby={labelId}
          aria-pressed={playing}
          onClick={playing ? props.onPause : props.onPlay}
        >
          <span className="run-scrubber__icon" data-playing={playing ? '' : undefined} />
        </button>
        <span id={labelId} className="run-scrubber__label">
          {COPY.label}
        </span>
        <span className="run-scrubber__legend">{COPY.marks}</span>
      </div>
      <div className="run-scrubber__bar">
        <div
          className="run-scrubber__track"
          role="slider"
          tabIndex={0}
          aria-label={COPY.label}
          aria-valuemin={0}
          aria-valuemax={spanMs}
          aria-valuenow={clamp(playheadMs, spanMs)}
          aria-valuetext={at}
          onPointerDown={onPointerDown}
          onKeyDown={onKeyDown}
        >
          <span className="run-scrubber__fill" style={{ width: pct(playheadMs, spanMs) }} />
          <span className="run-scrubber__thumb" style={{ left: pct(playheadMs, spanMs) }} />
        </div>
        <ScrubberMarks marks={marks} spanMs={spanMs} onJump={props.onJump} />
      </div>
      <span className="run-scrubber__times">{at}</span>
    </div>
  )
}
