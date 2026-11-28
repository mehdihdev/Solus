// SOLUSDEV-330 P8-34: Review's panel (spec 1.22 "review", 1.24 `SYNC_COPY.review`; docs/wireflows/
// workspace.md "Review's panel"). `[Review changes]` starts a staged sync: `Fetching: up to N
// calls` first, then what would change (the Used-by rows first, the counts, the calls spent,
// Apply and Discard, the expiry), the stale and failed lines, and Apply posting once. The review
// is read when it starts and again on a `graph.changed` frame, never polled. The client is mocked
// (the routes land with P8-29 and P8-30). Names are ingested text and render as text.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import { useLiveRevisionStore } from '../../../store/liveRevisionStore'
import { findingsLiveKey } from '../useFindings'
import * as syncApi from './syncApi'
import type { NodeReview, SyncSectionData } from './syncApi'
import { SYNC_COPY } from './syncCopy.constants'
import { ReviewButton, ReviewPanel } from './ReviewPanel'
import { useNodeReview } from './useNodeReview'

vi.mock('./syncApi', () => ({
  postNodeReview: vi.fn(),
  getNodeReview: vi.fn(),
  applyNodeReview: vi.fn()
}))

const ENTITY = '00000000-0000-4000-8000-000000000001'
const SOURCE = '00000000-0000-4000-8000-000000000002'
const PART = '00000000-0000-4000-8000-000000000003'
const OTHER = '00000000-0000-4000-8000-000000000004'
const REVIEW = '00000000-0000-4000-8000-000000000006'
const OPEN = '00000000-0000-4000-8000-000000000007'
const JOB = '00000000-0000-4000-8000-000000000005'
const MINUTE = 60_000

const section = (over: Partial<SyncSectionData> = {}): SyncSectionData => ({
  entity_id: ENTITY,
  source_id: SOURCE,
  source_name: 'Arm CAD',
  provider_label: 'CadHost',
  unit: { key: 'doc1', scope: 'document', label: 'Arm assembly' },
  synced_at: '2026-11-20T10:00:00Z',
  checked: false,
  commit: null,
  source_changed: null,
  sync_policy: 'tell_me',
  policy_default: true,
  cost: { estimate: 14, used: 212, allowance: 2500, band: 'ok', notices_free: true, counted: true },
  can_spend: true,
  owner_name: null,
  spend_refusal: null,
  used_by: { twin: true, parts: [], more: 0 },
  review_id: null,
  ...over
})

const review = (over: Partial<NodeReview> = {}): NodeReview => ({
  review_id: REVIEW,
  state: 'running',
  entity_id: ENTITY,
  unit_key: 'doc1',
  expires_at: null,
  calls: null,
  reason: null,
  changes: null,
  apply: null,
  ...over
})

/** A review that is ready: two Used-by rows, the counts, the calls spent, twelve minutes left. */
const ready = (over: Partial<NodeReview> = {}): NodeReview =>
  review({
    state: 'ready',
    expires_at: new Date(Date.now() + 12 * MINUTE - 1000).toISOString(),
    calls: 9,
    changes: {
      used_by: [
        { id: PART, name: 'shoulder_link', change: 'geometry' },
        { id: OTHER, name: 'forearm', change: 'unchanged' }
      ],
      created: 1,
      updated: 2,
      deleted: 0,
      relations_changed: 3
    },
    ...over
  })

function Harness({ data }: { data: SyncSectionData }): React.JSX.Element {
  const state = useNodeReview('p1', data)
  return (
    <div>
      <ReviewButton review={state} />
      <ReviewPanel review={state} />
    </div>
  )
}

const graphChanged = (): void =>
  act(() => useLiveRevisionStore.getState().bump([findingsLiveKey('p1')]))

const reviewButton = (): HTMLElement =>
  screen.getByRole('button', { name: SYNC_COPY.reviewChanges })

async function opened(answer: NodeReview, data = section()): Promise<void> {
  vi.mocked(syncApi.getNodeReview).mockResolvedValue(answer)
  render(<Harness data={data} />)
  fireEvent.click(reviewButton())
  await waitFor(() => expect(syncApi.getNodeReview).toHaveBeenCalled())
}

beforeEach(() => {
  vi.mocked(syncApi.postNodeReview).mockResolvedValue({ review_id: REVIEW, state: 'queued' })
})

afterEach(() => {
  vi.useRealTimers()
  vi.clearAllMocks()
})

describe('ReviewPanel while it fetches', () => {
  it('starts a review once and shows `Fetching: up to N calls` first', async () => {
    await opened(review())

    expect(await screen.findByText('Fetching: up to 14 calls')).toBeInTheDocument()
    expect(screen.queryByText(SYNC_COPY.review.title)).toBeNull()
    expect(syncApi.postNodeReview).toHaveBeenCalledTimes(1)
    expect(syncApi.postNodeReview).toHaveBeenCalledWith('p1', ENTITY)
    expect(syncApi.getNodeReview).toHaveBeenCalledWith('p1', REVIEW)
    expect(reviewButton()).toBeDisabled()
  })

  it('reads the review again on a graph.changed frame, and is never polled', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    await opened(review())
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30 * MINUTE)
    })
    expect(syncApi.getNodeReview).toHaveBeenCalledTimes(1)
    vi.mocked(syncApi.getNodeReview).mockResolvedValue(ready())

    graphChanged()

    expect(await screen.findByText(SYNC_COPY.review.title)).toBeInTheDocument()
    expect(syncApi.getNodeReview).toHaveBeenCalledTimes(2)
  })

  it("reads the person's open review instead of starting another", async () => {
    await opened(review({ review_id: OPEN }), section({ review_id: OPEN }))

    expect(syncApi.getNodeReview).toHaveBeenCalledWith('p1', OPEN)
    expect(syncApi.postNodeReview).not.toHaveBeenCalled()
  })

  it("shows a refused start's message in the slot", async () => {
    vi.mocked(syncApi.postNodeReview).mockRejectedValue(
      new ApiError(409, 'review_in_flight', 'A review of yours is already running.')
    )
    render(<Harness data={section()} />)

    fireEvent.click(reviewButton())

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'A review of yours is already running.'
    )
    expect(reviewButton()).toBeEnabled()
  })
})

describe('ReviewPanel when the review is ready', () => {
  it('shows the Used-by rows first, the counts, the calls spent, the buttons and the expiry', async () => {
    await opened(ready())

    const title = await screen.findByText(SYNC_COPY.review.title)
    const row = screen.getByText('shoulder_link').closest('li') as HTMLElement
    expect(row).toHaveTextContent('shape changed')
    expect(screen.getByText('forearm').closest('li')).toHaveTextContent('unchanged')
    const counts = screen.getByText('1 added · 2 changed · 0 removed')
    expect(title.compareDocumentPosition(row) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(row.compareDocumentPosition(counts) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(screen.getByText('9 calls spent')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: SYNC_COPY.review.apply })).toBeEnabled()
    expect(screen.getByRole('button', { name: SYNC_COPY.review.discard })).toBeEnabled()
    expect(screen.getByText('This review is kept for 12 more minutes.')).toBeInTheDocument()
    expect(screen.queryByText('Fetching: up to 14 calls')).toBeNull()
  })
})

describe('ReviewPanel Apply', () => {
  it('applies once, then closes the panel when the review reads applied (A23 a)', async () => {
    vi.mocked(syncApi.applyNodeReview).mockResolvedValue({ job_id: JOB })
    await opened(ready())
    const apply = await screen.findByRole('button', { name: SYNC_COPY.review.apply })

    fireEvent.click(apply)
    fireEvent.click(apply)
    await waitFor(() => expect(apply).toBeDisabled())
    vi.mocked(syncApi.getNodeReview).mockResolvedValue(review({ state: 'applied' }))
    graphChanged()

    await waitFor(() => expect(screen.queryByText(SYNC_COPY.review.title)).toBeNull())
    expect(syncApi.applyNodeReview).toHaveBeenCalledTimes(1)
    expect(syncApi.applyNodeReview).toHaveBeenCalledWith('p1', REVIEW)
    expect(reviewButton()).toBeEnabled()
  })

  it('reads the stale line when the source moved past the review', async () => {
    vi.mocked(syncApi.applyNodeReview).mockRejectedValue(new ApiError(409, 'review_stale', 'stale'))
    await opened(ready())

    fireEvent.click(await screen.findByRole('button', { name: SYNC_COPY.review.apply }))

    expect(await screen.findByText(SYNC_COPY.review.stale)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: SYNC_COPY.review.apply })).toBeNull()
    expect(reviewButton()).toBeEnabled()
  })

  it("shows another refused apply's message in the slot", async () => {
    vi.mocked(syncApi.applyNodeReview).mockRejectedValue(
      new ApiError(409, 'review_expired', 'This review has expired.')
    )
    await opened(ready())

    fireEvent.click(await screen.findByRole('button', { name: SYNC_COPY.review.apply }))

    expect(await screen.findByRole('alert')).toHaveTextContent('This review has expired.')
  })

  it('discards with no call, and the next review starts afresh', async () => {
    await opened(ready())

    fireEvent.click(await screen.findByRole('button', { name: SYNC_COPY.review.discard }))

    expect(screen.queryByText(SYNC_COPY.review.title)).toBeNull()
    expect(syncApi.applyNodeReview).not.toHaveBeenCalled()
    vi.mocked(syncApi.getNodeReview).mockResolvedValue(review())
    fireEvent.click(reviewButton())
    await waitFor(() => expect(syncApi.postNodeReview).toHaveBeenCalledTimes(2))
  })

  it('renders names as text, never markup', async () => {
    const hostile = '<img src=x onerror=alert(1)>'
    await opened(
      ready({
        changes: {
          used_by: [{ id: PART, name: hostile, change: 'added' }],
          created: 1,
          updated: 0,
          deleted: 0,
          relations_changed: 0
        }
      })
    )

    expect(await screen.findByText(hostile)).toBeInTheDocument()
    expect(document.querySelector('img')).toBeNull()
  })
})

describe('ReviewPanel when the review ended', () => {
  it('reads the failed line, offers no Apply, and allows another review', async () => {
    await opened(review({ state: 'failed', reason: 'review_too_large' }))

    expect(await screen.findByText(SYNC_COPY.review.failed)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: SYNC_COPY.review.apply })).toBeNull()
    expect(reviewButton()).toBeEnabled()
  })

  it('draws nothing for an expired review, so a new one can start', async () => {
    await opened(review({ state: 'expired' }), section({ review_id: REVIEW }))

    await waitFor(() => expect(reviewButton()).toBeEnabled())
    expect(screen.queryByText(SYNC_COPY.review.title)).toBeNull()
    fireEvent.click(reviewButton())
    await waitFor(() => expect(syncApi.postNodeReview).toHaveBeenCalledTimes(1))
  })

  it('draws no fetching line for a source with no call cost', async () => {
    await opened(review(), section({ cost: null }))

    await act(async () => undefined)
    expect(screen.queryByText(/Fetching/)).toBeNull()
  })
})
