// Review's panel (SOLUSDEV-330 P8-34, spec 1.22 "review", 1.24 `SYNC_COPY.review`; docs/wireflows/
// workspace.md "Review's panel"). `[Review changes]` starts a staged sync (`POST .../sync/review`:
// the calls are spent once, Apply spends none): `Fetching: up to N calls` first, with `[Discard]`
// (a review an API restart left fetching is never a locked panel), then what would change, the
// Used-by rows first, the counts, the calls spent, `[Apply]` (posts once) and `[Discard]`, and
// how long the review is kept. After Apply's 202 the panel follows the review to `applied`
// (`useNodeReview`). Every name is ingested data and renders as React text only.
import { Button } from '../../../components/ui/Button'
import type { NodeReview } from './syncApi'
import { SYNC_COPY } from './syncCopy.constants'
import { reviewFetching, type NodeReviewState } from './useNodeReview'

const MINUTE = 60_000

/** `[Review changes]`, beside the sync button; it waits while a review is open. */
export function ReviewButton({ review }: { review: NodeReviewState }): React.JSX.Element {
  return (
    <Button
      kind="soft"
      size="sm"
      disabled={review.busy || review.open !== null}
      onClick={review.start}
    >
      {SYNC_COPY.reviewChanges}
    </Button>
  )
}

const minutesLeft = (iso: string, now: number): number =>
  Math.max(0, Math.ceil((Date.parse(iso) - now) / MINUTE))

function Changes({ changes }: { changes: NonNullable<NodeReview['changes']> }): React.JSX.Element {
  return (
    <>
      <ul className="sync-review-rows">
        {changes.used_by.map((row) => (
          <li key={row.id}>
            <span>{row.name}</span>{' '}
            <span className="sync-review-change" data-change={row.change}>
              {SYNC_COPY.review.change[row.change]}
            </span>
          </li>
        ))}
      </ul>
      <p className="sync-line">
        {SYNC_COPY.review.counts(changes.created, changes.updated, changes.deleted)}
      </p>
    </>
  )
}

/** The ready review; while its Apply runs the buttons wait. The minutes count from the read. */
function Ready({
  review,
  now,
  state
}: {
  review: NodeReview
  now: number
  state: NodeReviewState
}): React.JSX.Element {
  const waiting = state.busy || state.applying
  return (
    <>
      <h4>{SYNC_COPY.review.title}</h4>
      {review.changes && <Changes changes={review.changes} />}
      {review.calls !== null && <p className="sync-line">{SYNC_COPY.review.spent(review.calls)}</p>}
      <div className="sync-buttons">
        <Button kind="soft" size="sm" disabled={waiting} onClick={state.apply}>
          {SYNC_COPY.review.apply}
        </Button>
        <Button size="sm" disabled={waiting} onClick={state.discard}>
          {SYNC_COPY.review.discard}
        </Button>
      </div>
      {review.expires_at !== null && (
        <p className="sync-line">{SYNC_COPY.review.expires(minutesLeft(review.expires_at, now))}</p>
      )}
    </>
  )
}

const NOTICE_WORDS = {
  stale: SYNC_COPY.review.stale,
  failed: SYNC_COPY.review.failed,
  applyFailed: SYNC_COPY.review.applyFailed,
  expired: SYNC_COPY.review.expired
} as const

/** The lines around the review: what it fetches, what a closed one or an Apply left. */
function lines({ open, notice, estimate }: NodeReviewState): string[] {
  const words =
    reviewFetching(open) && estimate !== null ? [SYNC_COPY.review.fetching(estimate)] : []
  return notice === null ? words : [...words, NOTICE_WORDS[notice]]
}

/** The review as it stands: `[Discard]` while it fetches, then the ready review. */
function Body({ review }: { review: NodeReviewState }): React.JSX.Element | null {
  const { open } = review
  if (reviewFetching(open)) {
    return (
      <div className="sync-buttons">
        <Button size="sm" onClick={review.discard}>
          {SYNC_COPY.review.discard}
        </Button>
      </div>
    )
  }
  const ready = open?.review?.state === 'ready' ? open.review : null
  return ready && open && <Ready review={ready} now={open.readAt} state={review} />
}

/** The open review (fetching, then ready), or the line a closed one left, and any refusal. */
export function ReviewPanel({ review }: { review: NodeReviewState }): React.JSX.Element | null {
  const { open, notice, refusal } = review
  if (open === null && notice === null && refusal === null) return null
  return (
    <div className="sync-review" aria-busy={reviewFetching(open) || review.applying}>
      {lines(review).map((line) => (
        <p key={line} className="sync-line">
          {line}
        </p>
      ))}
      <Body review={review} />
      {refusal && (
        <p className="sync-refusal" role="alert">
          {refusal}
        </p>
      )}
    </div>
  )
}
