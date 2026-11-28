// Review's hook (SOLUSDEV-330 P8-34, spec 1.22 "review"; P8 amendment A23 a, b; docs/wireflows/
// workspace.md "Review's panel"). `[Review changes]` opens the person's open review
// (`section.review_id`) or starts one; the review is read when it opens and again on a
// `graph.changed` frame of the project while it fetches, never polled. Apply's 202 does not
// close it: the Apply settles after the response, so the review is followed to how it ended. The
// frame baseline is taken before the Apply posts (a frame during the post still counts), and the
// review is read on each later frame and each later read of the section, so a lost frame never
// leaves the panel waiting for ever. A stale Apply closes with the stale line, a failed one leaves
// the review `ready` again, so it is applied again with no new fetch (A22 d: the calls are spent
// once), and a review that expired while followed closes with the expired line. An Apply post
// with no answer or a 5xx shows its line and reads the review at once (no frame need come): an
// Apply queued or running is followed, else the review shows with Apply offered and the line;
// that read refused too, the review shows with Apply offered and the read's line (a follow a
// 202 or a read confirmed waits on through a refused read); only a 4xx is a plain refusal. The review reads
// `ready` until the commit lands: every `ready` read is judged by its newest Apply (`apply`):
// queued or running, the panel follows it, also for a review reopened after the panel lost it;
// failed, it says so; else the review shows. Any answered read clears an earlier read's refusal.
// Discard closes it here (no call) also while it fetches, and the next press starts afresh.
import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError } from '../../../lib/api/envelope.types'
import { useLiveRevisionSum } from '../../live/useLiveRefetch'
import { findingsLiveKey } from '../useFindings'
import {
  applyNodeReview,
  getNodeReview,
  postNodeReview,
  type ApplyJobState,
  type NodeReview,
  type ReviewState,
  type SyncSectionData
} from './syncApi'

const STALE_CODE = 'review_stale'
/** A review still fetching: it is read again on the next `graph.changed` frame. */
const FETCHING: ReadonlySet<ReviewState> = new Set(['queued', 'running'])
/** An Apply under way: the panel follows the review until it says how the Apply ended. */
const UNDER_WAY: ReadonlySet<ApplyJobState> = new Set(['queued', 'running'])

export type ReviewNotice = 'stale' | 'failed' | 'applyFailed' | 'expired' | null

export interface OpenReview {
  id: string
  review: NodeReview | null // null until the first read answers
  /** When the last read answered (ms since the epoch); 0 before it. */
  readAt: number
  /** While its Apply runs: the reads' clock (frames and section reads) when the Apply was posted,
   *  or when a read found it under way (the review is read again on a later tick); else null. */
  applyingSince: number | null
  /** Following an Apply whose post had no clear answer, before any read found it under way: a
   *  refused read then drops the follow (nothing may run, and no frame need come). */
  unconfirmed: boolean
}

export interface NodeReviewState {
  /** The review the panel shows; null while none is open. */
  open: OpenReview | null
  /** True from Apply's 202 until the review reads how the Apply ended. */
  applying: boolean
  /** The node's estimate (`cost.estimate`); null for a source with no call cost. */
  estimate: number | null
  notice: ReviewNotice
  /** A refused start, read or apply: its message, for the panel's slot. */
  refusal: string | null
  busy: boolean
  start: () => void
  apply: () => void
  discard: () => void
}

/** What a read does to the panel: show the review (with a line), close it, or follow its Apply. */
type ReadOutcome =
  | { kind: 'show'; notice: ReviewNotice }
  | { kind: 'close'; notice: ReviewNotice; remember: boolean }
  | { kind: 'follow' }

const SHOW: ReadOutcome = { kind: 'show', notice: null }
const FOLLOW: ReadOutcome = { kind: 'follow' }

const messageOf = (error: unknown): string | null =>
  error instanceof Error && error.message ? error.message : null
const isStale = (error: unknown): boolean => error instanceof ApiError && error.code === STALE_CODE
/** A definite refusal (a 4xx): nothing was queued. */
const isRefused = (error: unknown): boolean =>
  error instanceof ApiError && error.status >= 400 && error.status < 500
const opening = (id: string): OpenReview => ({
  id,
  review: null,
  readAt: 0,
  applyingSince: null,
  unconfirmed: false
})
/** The review as a read shows it: no Apply followed. */
const shown = (review: NodeReview): OpenReview => ({
  ...opening(review.review_id),
  review,
  readAt: Date.now()
})
/** A review read with its Apply under way, followed from the read's clock `at`. */
const following = (review: NodeReview, at: number): OpenReview => ({
  ...shown(review),
  applyingSince: at
})
/** A refused read: an unconfirmed follow is dropped, a confirmed one keeps waiting. */
const dropUnconfirmed = (now: OpenReview | null): OpenReview | null =>
  now?.unconfirmed ? { ...now, applyingSince: null, unconfirmed: false } : now
/** A read found the Apply under way: the follow is confirmed. */
const confirm = (now: OpenReview | null): OpenReview | null =>
  now?.unconfirmed ? { ...now, unconfirmed: false } : now

/** A review that is open and still fetching (not one whose Apply runs). */
export const reviewFetching = (open: OpenReview | null): boolean =>
  open !== null &&
  open.applyingSince === null &&
  (open.review === null || FETCHING.has(open.review.state))

/** A `ready` read, the panel following an Apply or not: the commit has not landed yet. Its
 *  newest Apply says what to do: queued or running, follow it to its end; failed, the stale
 *  line (stale) or "Apply again"; none, or one that ended otherwise, the review shows. */
function readyOutcome({ apply }: NodeReview): ReadOutcome {
  if (apply !== null && UNDER_WAY.has(apply.state)) return FOLLOW
  if (apply?.state !== 'failed') return SHOW
  if (apply.reason === STALE_CODE) return { kind: 'close', notice: 'stale', remember: true }
  return { kind: 'show', notice: 'applyFailed' }
}

/** A read, by state; `applying` when the panel follows an Apply. A closed review is remembered
 *  (the section's `review_id` may name it until it re-reads) unless it may be `ready` again: an
 *  `applied` read during an Apply may come before the Apply settled. */
function outcomeOf(review: NodeReview, applying: boolean): ReadOutcome {
  const { state } = review
  if (FETCHING.has(state)) return applying ? FOLLOW : SHOW
  if (state === 'ready') return readyOutcome(review)
  if (state === 'failed') {
    const notice = review.reason === STALE_CODE ? 'stale' : 'failed'
    return { kind: 'close', notice, remember: true }
  }
  if (state === 'expired' && applying) return { kind: 'close', notice: 'expired', remember: true }
  return { kind: 'close', notice: null, remember: !(applying && state === 'applied') }
}

/** The reads' clock: `frames` moves on a `graph.changed` frame of the project; `all` also on
 *  each later answer of the section's read; `latest` is `all` for a promise's answer to read. */
interface ReadClock {
  frames: number
  all: number
  latest: { readonly current: number }
}

/** The read when a review opens, again on `graph.changed` while it fetches, and while an Apply
 *  is followed on each later frame or section read until the review says how the Apply ended.
 *  `onRead` gets the clock as the read was sent (a review found under way is followed from it). */
function useReviewRead(
  projectId: string | null,
  open: OpenReview | null,
  { frames, all, latest }: ReadClock,
  onRead: (review: NodeReview, applying: boolean, at: number) => void,
  onRefused: (error: unknown) => void
): void {
  const id = open?.id ?? null
  const since = open?.applyingSince ?? null
  const applying = since !== null
  const tick = applying ? all : frames
  const due = applying ? tick > since : reviewFetching(open)
  useEffect(() => {
    if (!projectId || id === null || !due) return
    let live = true
    const at = latest.current
    getNodeReview(projectId, id).then(
      (review) => {
        if (live) onRead(review, applying, at)
      },
      (error: unknown) => {
        if (live) onRefused(error)
      }
    )
    return () => {
      live = false
    }
  }, [projectId, id, due, applying, tick, latest, onRead, onRefused])
}

/** One write at a time: a second press while one posts does nothing. */
function useOneAtATime(): [boolean, (run: () => Promise<void>) => void] {
  const [busy, setBusy] = useState(false)
  const posting = useRef(false)
  const guarded = useCallback((run: () => Promise<void>): void => {
    if (posting.current) return
    posting.current = true
    setBusy(true)
    void run().finally(() => {
      posting.current = false
      setBusy(false)
    })
  }, [])
  return [busy, guarded]
}

/** How many times the section was read again: each answered read is a new object. */
function useSectionReads(section: SyncSectionData): number {
  const [seen, setSeen] = useState({ section, reads: 0 })
  if (seen.section === section) return seen.reads
  setSeen({ section, reads: seen.reads + 1 })
  return seen.reads + 1
}

/** The reads' clock: the project's live revision, plus the section's reads (`ReadClock`). */
function useReadClock(projectId: string | null, section: SyncSectionData): ReadClock {
  const frames = useLiveRevisionSum([projectId ? findingsLiveKey(projectId) : null])
  const all = frames + useSectionReads(section)
  const latest = useRef(all)
  useEffect(() => {
    latest.current = all
  }, [all])
  return { frames, all, latest }
}

interface RefusalLine {
  refusal: string | null
  /** Shows a refusal; `keep`: an Apply post's line that outlives the one read sent after it. */
  refuse: (error: unknown, keep?: boolean) => void
  clear: () => void
  /** A read answered: it supersedes a refused one, and a kept line unless the review closes. */
  answered: (closing: boolean) => void
}

/** The panel's refusal slot (a refused start, read or apply). */
function useRefusalLine(): RefusalLine {
  const [refusal, setRefusal] = useState<string | null>(null)
  const kept = useRef(false)
  const refuse = useCallback((error: unknown, keep = false): void => {
    kept.current = keep
    setRefusal(messageOf(error))
  }, [])
  const clear = useCallback((): void => {
    kept.current = false
    setRefusal(null)
  }, [])
  const answered = useCallback((closing: boolean): void => {
    if (!kept.current || closing) setRefusal(null)
    kept.current = false
  }, [])
  return { refusal, refuse, clear, answered }
}

export function useNodeReview(projectId: string | null, section: SyncSectionData): NodeReviewState {
  const [open, setOpen] = useState<OpenReview | null>(null)
  const [notice, setNotice] = useState<ReviewNotice>(null)
  const { refusal, refuse, clear, answered } = useRefusalLine()
  const [busy, guarded] = useOneAtATime()
  const clock = useReadClock(projectId, section)
  const { latest } = clock
  // The review last closed here for good: the section's `review_id` may still name it.
  const closed = useRef<string | null>(null)
  const close = useCallback((id: string, next: ReviewNotice, remember = true): void => {
    if (remember) closed.current = id
    setOpen(null)
    setNotice(next)
  }, [])
  const onRead = useCallback(
    (review: NodeReview, applying: boolean, at: number): void => {
      const outcome = outcomeOf(review, applying)
      answered(outcome.kind === 'close')
      if (outcome.kind === 'close') return close(review.review_id, outcome.notice, outcome.remember)
      // An Apply found under way: its follow is confirmed, or (a reopened review) starts.
      if (outcome.kind === 'follow') return setOpen(applying ? confirm : following(review, at))
      setOpen(shown(review))
      setNotice(outcome.notice)
    },
    [close, answered]
  )
  const onRefused = useCallback(
    (error: unknown): void => {
      refuse(error)
      setOpen(dropUnconfirmed)
    },
    [refuse]
  )
  useReviewRead(projectId, open, clock, onRead, onRefused)
  const start = useCallback((): void => {
    if (!projectId || open !== null) return
    setNotice(null)
    clear()
    const reuse = section.review_id
    if (reuse !== null && reuse !== closed.current) return setOpen(opening(reuse))
    guarded(() =>
      postNodeReview(projectId, section.entity_id).then(
        ({ review_id }) => setOpen(opening(review_id)),
        refuse
      )
    )
  }, [projectId, open, section.review_id, section.entity_id, guarded, refuse, clear])
  const apply = useCallback((): void => {
    const review = open?.review
    if (!projectId || open?.applyingSince !== null || review?.state !== 'ready') return
    const id = review.review_id
    // The baseline before the post: a frame that comes while it posts is read after the 202.
    const since = latest.current
    setNotice(null)
    clear()
    // Follow the review from `from` on: a read is sent on the next tick past it.
    const follow = (from: number, unconfirmed = false): void =>
      setOpen((now) => (now?.id === id ? { ...now, applyingSince: from, unconfirmed } : now))
    guarded(() =>
      applyNodeReview(projectId, id).then(
        () => follow(since), // the next frame or section read settles it
        (error: unknown) => {
          if (isStale(error)) return close(id, 'stale')
          if (isRefused(error)) return refuse(error)
          // No answer or a 5xx: the server may have queued it, or not, and no frame need come.
          // The review is read at once (the clock already passed `since - 1`) and followed;
          // the line stays over that read. Refused too, the follow is dropped (`unconfirmed`).
          refuse(error, true)
          follow(since - 1, true)
        }
      )
    )
  }, [projectId, open, guarded, latest, close, refuse, clear])
  const discard = useCallback((): void => {
    if (open !== null) close(open.id, null)
  }, [open, close])
  const estimate = section.cost?.estimate ?? null
  const applying = (open?.applyingSince ?? null) !== null
  return { open, applying, estimate, notice, refusal, busy, start, apply, discard }
}
