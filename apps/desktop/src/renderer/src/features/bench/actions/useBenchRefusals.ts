/**
 * The refusal in the header's one message slot (live-bench.md §3, §15). A refusal is the answer
 * to the person's last act (an add, a take-off, a recording): their next act on the bench clears
 * it, so the slot shows the answer to that act. A line that arrives after a refusal (the part
 * read fails, the stream is blocked) clears it too, so the refusal never hides `Retry` or the
 * blocked line for good; a refusal that arrives after such a line shows until the next act.
 * Such a line is not the person's act: it forgets the refusals only (`dismissRefusal` where a
 * source has one), so a line a source keeps until the person's act (a recording that ended by
 * itself) is shown again when the slot frees.
 */
import { useCallback, useEffect, useLayoutEffect, useRef } from 'react'

/** What an action hook gives the slot: its refusal, and the way to forget it. */
export interface RefusalSource {
  error: string | null
  /** The person's act: forgets the refusal and whatever else the source keeps until such an act. */
  dismissError: () => void
  /** Forgets the refusal only; a source without it has nothing else to keep. */
  dismissRefusal?: () => void
}

/** The lines of the slot that stand for as long as their cause does. */
export interface StandingLines {
  /** The part read failed (the line with `Retry`). */
  failed: boolean
  /** The live stream is blocked for this account. */
  blocked: boolean
}

export interface BenchRefusals {
  /** The refusal the slot shows, else null. */
  text: string | null
  /** Forgets every refusal. */
  clear: () => void
  /** `run` as an act of the person: every refusal is forgotten before it runs. */
  acting: <A extends unknown[], R>(run: (...args: A) => R) => (...args: A) => R
}

export function useBenchRefusals(
  sources: readonly RefusalSource[],
  lines: StandingLines
): BenchRefusals {
  const latest = useRef(sources)
  useLayoutEffect(() => {
    latest.current = sources
  })
  const clear = useCallback((): void => {
    for (const source of latest.current) source.dismissError()
  }, [])
  const { failed, blocked } = lines
  const was = useRef(lines)
  useEffect(() => {
    const arrived = (failed && !was.current.failed) || (blocked && !was.current.blocked)
    was.current = { failed, blocked }
    if (!arrived) return
    for (const source of latest.current) (source.dismissRefusal ?? source.dismissError)()
  }, [failed, blocked])
  const acting: BenchRefusals['acting'] =
    (run) =>
    (...args) => {
      clear()
      return run(...args)
    }
  return { text: sources.find((source) => source.error !== null)?.error ?? null, clear, acting }
}
