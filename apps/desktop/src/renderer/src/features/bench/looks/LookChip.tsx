/**
 * The "SOL is watching" chip (SOLUSDEV-330 P7, live-bench.md §6, C5: wrist_cam): top right of a
 * camera's video area, in the Camera window and the Cameras window's tiles alike. It reads the
 * look status store (fed from the bench's 5 s session read: a look shorter than the poll may not
 * show) and counts a watch down on the window clock (`useWindowClock`, once a second), never
 * reading the time during render. Fixed copy only, as React text; never a model's word.
 */
import type { JSX } from 'react'
import { BENCH_COPY } from '../benchCopy.constants'
import { lookingAt } from '../data/benchLooks'
import { useWindowClock } from '../windows/benchWindowData'
import { useCameraLooks, type CameraLooks } from './lookStatusStore'
import './looks.css'

const NOTE_SEP = ' · '
const MS_PER_S = 1000
const S_PER_MIN = 60

/** The whole seconds left before `until` (a part second counts), as `m:ss`. */
function lookChipLeft(until: string | null, now: Date): string {
  const ms = until === null ? 0 : Date.parse(until) - now.getTime()
  const seconds = Math.max(Math.ceil(ms / MS_PER_S), 0)
  const rest = String(seconds % S_PER_MIN).padStart(2, '0')
  return `${Math.floor(seconds / S_PER_MIN)}:${rest}`
}

/** The tooltip, with the note's words after a `·` when the session's looks carry one. */
function lookChipTitle({ looks, calls }: CameraLooks): string {
  const { look } = BENCH_COPY
  const tooltip = look.tooltip(looks.used, looks.cap, calls)
  return looks.note === null ? tooltip : `${tooltip}${NOTE_SEP}${look.notes[looks.note]}`
}

export function LookChip({ partId }: { partId: string }): JSX.Element | null {
  const status = useCameraLooks(partId)
  const now = new Date(useWindowClock())
  const state = lookingAt(status?.looks ?? null, partId, now)
  if (status === null || state === null) return null
  const { look } = BENCH_COPY
  const words =
    state === 'look'
      ? look.watching
      : look.watchingFor(lookChipLeft(status.looks.watchingUntil, now))
  return (
    <span className="bench-look-chip" title={lookChipTitle(status)}>
      {words}
    </span>
  )
}
