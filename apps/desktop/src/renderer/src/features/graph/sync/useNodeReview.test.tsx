// SOLUSDEV-330 P8b review round 1 (P8 amendment A23 a, b): Review's panel after `[Apply]` and
// with a review left fetching. Apply's 202 does not close the panel: it follows the review on
// the next `graph.changed` frame to `applied`, shows a stale or failed Apply in its words, and a
// review that is `ready` again is applied again with no new fetch. A review left `queued` or
// `running` (an API restart) offers Discard, and the next `[Review changes]` starts afresh. The
// client is mocked.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import { useLiveRevisionStore } from '../../../store/liveRevisionStore'
import { findingsLiveKey } from '../useFindings'
import { ReviewButton, ReviewPanel } from './ReviewPanel'
import * as syncApi from './syncApi'
import type { ApplyJobState, NodeReview, ReviewState, SyncSectionData } from './syncApi'
import { SYNC_COPY } from './syncCopy.constants'
import { useNodeReview } from './useNodeReview'

vi.mock('./syncApi', () => ({
  postNodeReview: vi.fn(),
  getNodeReview: vi.fn(),
  applyNodeReview: vi.fn()
}))

const ENTITY = '00000000-0000-4000-8000-000000000001'
const SOURCE = '00000000-0000-4000-8000-000000000002'
const PART = '00000000-0000-4000-8000-000000000003'
const JOB = '00000000-0000-4000-8000-000000000005'
const REVIEW = '00000000-0000-4000-8000-000000000006'
const LEFT = '00000000-0000-4000-8000-000000000008'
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

const ready = (over: Partial<NodeReview> = {}): NodeReview =>
  review({
    state: 'ready',
    expires_at: new Date(Date.now() + 12 * MINUTE).toISOString(),
    calls: 9,
    changes: {
      used_by: [{ id: PART, name: 'shoulder_link', change: 'geometry' }],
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

/** The review `ready` with its Apply (the 202's job) standing as `state`. */
const readyApplying = (state: ApplyJobState, reason: string | null = null): NodeReview =>
  ready({ apply: { job_id: JOB, state, reason } })

const liveRevision = (): number =>
  useLiveRevisionStore.getState().revisions[findingsLiveKey('p1')] ?? 0
const graphChanged = (): void =>
  act(() => useLiveRevisionStore.getState().bump([findingsLiveKey('p1')]))
const reviewButton = (): HTMLElement =>
  screen.getByRole('button', { name: SYNC_COPY.reviewChanges })
const applyButton = (): Promise<HTMLElement> =>
  screen.findByRole('button', { name: SYNC_COPY.review.apply })

/** Opens a ready review (POSTed, so it is `REVIEW`) and presses Apply; the 202 has answered. */
async function applied(data = section()): Promise<ReturnType<typeof render>> {
  vi.mocked(syncApi.getNodeReview).mockResolvedValue(ready())
  const view = render(<Harness data={data} />)
  fireEvent.click(reviewButton())
  fireEvent.click(await applyButton())
  await waitFor(() => expect(syncApi.applyNodeReview).toHaveBeenCalledTimes(1))
  await act(async () => undefined)
  return view
}

beforeEach(() => {
  vi.mocked(syncApi.postNodeReview).mockResolvedValue({ review_id: REVIEW, state: 'queued' })
  vi.mocked(syncApi.applyNodeReview).mockResolvedValue({ job_id: JOB })
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('useNodeReview after the Apply answered 202', () => {
  it('keeps the panel up, reads nothing at once, and closes when the review reads applied', async () => {
    await applied()

    expect(screen.getByText(SYNC_COPY.review.title)).toBeInTheDocument()
    expect(await applyButton()).toBeDisabled()
    expect(syncApi.getNodeReview).toHaveBeenCalledTimes(1)
    vi.mocked(syncApi.getNodeReview).mockResolvedValue(review({ state: 'applied' }))

    graphChanged()

    await waitFor(() => expect(screen.queryByText(SYNC_COPY.review.title)).toBeNull())
    expect(syncApi.getNodeReview).toHaveBeenCalledTimes(2)
    expect(reviewButton()).toBeEnabled()
  })

  it('shows the stale line when the commit found the node synced since the review', async () => {
    await applied()
    vi.mocked(syncApi.getNodeReview).mockResolvedValue(
      review({ state: 'failed', reason: 'review_stale' })
    )

    graphChanged()

    expect(await screen.findByText(SYNC_COPY.review.stale)).toBeInTheDocument()
    expect(screen.queryByText(SYNC_COPY.review.title)).toBeNull()
  })

  it.each<ApplyJobState>(['queued', 'running'])(
    'keeps waiting on a frame read while the Apply is %s: no failure line',
    async (state) => {
      await applied()
      vi.mocked(syncApi.getNodeReview).mockResolvedValue(readyApplying(state))

      graphChanged()

      await waitFor(() => expect(syncApi.getNodeReview).toHaveBeenCalledTimes(2))
      await act(async () => undefined)
      expect(screen.queryByText(SYNC_COPY.review.applyFailed)).toBeNull()
      expect(await applyButton()).toBeDisabled()
      vi.mocked(syncApi.getNodeReview).mockResolvedValue(review({ state: 'applied' }))

      graphChanged()

      await waitFor(() => expect(screen.queryByText(SYNC_COPY.review.title)).toBeNull())
      expect(screen.queryByText(SYNC_COPY.review.applyFailed)).toBeNull()
    }
  )

  it('shows the stale line when the review is still ready but its Apply failed stale', async () => {
    await applied()
    vi.mocked(syncApi.getNodeReview).mockResolvedValue(readyApplying('failed', 'review_stale'))

    graphChanged()

    expect(await screen.findByText(SYNC_COPY.review.stale)).toBeInTheDocument()
    expect(screen.queryByText(SYNC_COPY.review.applyFailed)).toBeNull()
  })

  it('says the Apply failed when the review is ready again, and applies it again with no fetch', async () => {
    await applied()
    vi.mocked(syncApi.getNodeReview).mockResolvedValue(readyApplying('failed', 'sync_error'))

    graphChanged()

    expect(await screen.findByText(SYNC_COPY.review.applyFailed)).toBeInTheDocument()
    const apply = await applyButton()
    await waitFor(() => expect(apply).toBeEnabled())
    fireEvent.click(apply)
    await waitFor(() => expect(syncApi.applyNodeReview).toHaveBeenCalledTimes(2))
    expect(syncApi.postNodeReview).toHaveBeenCalledTimes(1)
  })

  it('reopens a review that is ready again after the panel closed, instead of fetching again', async () => {
    const view = await applied()
    vi.mocked(syncApi.getNodeReview).mockResolvedValue(review({ state: 'applied' }))
    graphChanged()
    await waitFor(() => expect(reviewButton()).toBeEnabled())
    vi.mocked(syncApi.getNodeReview).mockResolvedValue(ready())
    view.rerender(<Harness data={section({ review_id: REVIEW })} />)

    fireEvent.click(reviewButton())

    expect(await applyButton()).toBeEnabled()
    expect(syncApi.postNodeReview).toHaveBeenCalledTimes(1)
  })
})

describe('useNodeReview with a review left fetching', () => {
  it.each<ReviewState>(['queued', 'running'])(
    'offers Discard on a %s review, and the next review starts afresh',
    async (state) => {
      vi.mocked(syncApi.getNodeReview).mockImplementation((_, id) =>
        Promise.resolve(review({ review_id: id, state }))
      )
      render(<Harness data={section({ review_id: LEFT })} />)
      fireEvent.click(reviewButton())
      expect(await screen.findByText('Fetching: up to 14 calls')).toBeInTheDocument()

      fireEvent.click(screen.getByRole('button', { name: SYNC_COPY.review.discard }))

      expect(screen.queryByText('Fetching: up to 14 calls')).toBeNull()
      expect(reviewButton()).toBeEnabled()
      fireEvent.click(reviewButton())
      await waitFor(() => expect(syncApi.getNodeReview).toHaveBeenLastCalledWith('p1', REVIEW))
      expect(syncApi.postNodeReview).toHaveBeenCalledTimes(1)
      expect(syncApi.postNodeReview).toHaveBeenCalledWith('p1', ENTITY)
    }
  )
})

/** Opens `data`'s own review (`review_id`), which reads as `read`. */
async function reopened(read: NodeReview, data = section({ review_id: REVIEW })): Promise<void> {
  vi.mocked(syncApi.getNodeReview).mockResolvedValue(read)
  render(<Harness data={data} />)
  fireEvent.click(reviewButton())
  await waitFor(() => expect(syncApi.getNodeReview).toHaveBeenCalledTimes(1))
  await act(async () => undefined)
}

describe('useNodeReview with a reopened review whose Apply was posted before', () => {
  it('follows an Apply still running: Apply and Discard wait, and an applied read closes it', async () => {
    await reopened(readyApplying('running'))

    expect(await applyButton()).toBeDisabled()
    expect(screen.getByRole('button', { name: SYNC_COPY.review.discard })).toBeDisabled()
    fireEvent.click(await applyButton())
    expect(syncApi.applyNodeReview).not.toHaveBeenCalled()
    vi.mocked(syncApi.getNodeReview).mockResolvedValue(review({ state: 'applied' }))

    graphChanged()

    await waitFor(() => expect(screen.queryByText(SYNC_COPY.review.title)).toBeNull())
  })

  it('says its Apply failed, and offers Apply again', async () => {
    await reopened(readyApplying('failed', 'sync_error'))

    expect(await screen.findByText(SYNC_COPY.review.applyFailed)).toBeInTheDocument()
    expect(await applyButton()).toBeEnabled()
  })

  it('closes with the stale line when its Apply failed stale', async () => {
    await reopened(readyApplying('failed', 'review_stale'))

    expect(await screen.findByText(SYNC_COPY.review.stale)).toBeInTheDocument()
    expect(screen.queryByText(SYNC_COPY.review.title)).toBeNull()
  })
})

describe('useNodeReview never waits for ever on an Apply', () => {
  it('reads the review once after the 202 when a frame came while the Apply posted', async () => {
    let answer: (job: { job_id: string }) => void = () => undefined
    vi.mocked(syncApi.applyNodeReview).mockReturnValue(
      new Promise((resolve) => {
        answer = resolve
      })
    )
    vi.mocked(syncApi.getNodeReview).mockResolvedValue(ready())
    render(<Harness data={section()} />)
    fireEvent.click(reviewButton())
    fireEvent.click(await applyButton())
    await waitFor(() => expect(syncApi.applyNodeReview).toHaveBeenCalledTimes(1))
    vi.mocked(syncApi.getNodeReview).mockResolvedValue(readyApplying('failed', 'sync_error'))
    const before = liveRevision()
    graphChanged()
    await waitFor(() => expect(liveRevision()).toBe(before + 1))

    await act(async () => answer({ job_id: JOB }))

    expect(await screen.findByText(SYNC_COPY.review.applyFailed)).toBeInTheDocument()
    expect(syncApi.getNodeReview).toHaveBeenCalledTimes(2)
  })

  it('reads the review again when the section is read again, and settles from it', async () => {
    const view = await applied()
    vi.mocked(syncApi.getNodeReview).mockResolvedValue(readyApplying('failed', 'sync_error'))

    view.rerender(<Harness data={section()} />)

    expect(await screen.findByText(SYNC_COPY.review.applyFailed)).toBeInTheDocument()
    expect(syncApi.getNodeReview).toHaveBeenCalledTimes(2)
  })

  it('settles on a ready read whose Apply job is no longer queued or running', async () => {
    await applied()
    vi.mocked(syncApi.getNodeReview).mockResolvedValue(readyApplying('succeeded'))

    graphChanged()

    await waitFor(() => expect(syncApi.getNodeReview).toHaveBeenCalledTimes(2))
    await waitFor(async () => expect(await applyButton()).toBeEnabled())
  })

  it('closes with the expired line when the review expired while its Apply was followed', async () => {
    await applied()
    vi.mocked(syncApi.getNodeReview).mockResolvedValue(
      review({ state: 'expired', apply: { job_id: JOB, state: 'running', reason: null } })
    )

    graphChanged()

    expect(await screen.findByText(SYNC_COPY.review.expired)).toBeInTheDocument()
    expect(screen.queryByText(SYNC_COPY.review.title)).toBeNull()
  })
})

const discardButton = (): HTMLElement =>
  screen.getByRole('button', { name: SYNC_COPY.review.discard })
const BUSY = 'The server is busy.'

/** Opens a ready review and presses Apply, whose post rejects with `error`; the reads after
 *  the first answer `after`, or are refused with it when it is an Error. */
async function applyRejected(error: unknown, after: NodeReview | Error = ready()): Promise<void> {
  vi.mocked(syncApi.applyNodeReview).mockRejectedValue(error)
  const first = vi.mocked(syncApi.getNodeReview).mockResolvedValueOnce(ready())
  if (after instanceof Error) first.mockRejectedValue(after)
  else first.mockResolvedValue(after)
  render(<Harness data={section()} />)
  fireEvent.click(reviewButton())
  fireEvent.click(await applyButton())
  await waitFor(() => expect(syncApi.applyNodeReview).toHaveBeenCalledTimes(1))
  await act(async () => undefined)
}

const UNCLEAR: [string, unknown][] = [
  ['no answer', new Error('Network down.')],
  ['a 5xx', new ApiError(503, 'unavailable', 'Network down.')]
]

describe('useNodeReview after an Apply post with no clear answer', () => {
  it.each(UNCLEAR)(
    'reads the review at once after %s, with no frame, and offers Apply again when none runs',
    async (_, error) => {
      await applyRejected(error)

      await waitFor(() => expect(syncApi.getNodeReview).toHaveBeenCalledTimes(2))
      await waitFor(async () => expect(await applyButton()).toBeEnabled())
      expect(screen.getByText(SYNC_COPY.review.title)).toBeInTheDocument()
      expect(screen.getByRole('alert')).toHaveTextContent('Network down.')
    }
  )

  it.each(UNCLEAR)(
    'keeps following after %s when the read at once finds the Apply running',
    async (_, error) => {
      await applyRejected(error, readyApplying('running'))

      await waitFor(() => expect(syncApi.getNodeReview).toHaveBeenCalledTimes(2))
      expect(await applyButton()).toBeDisabled()
      expect(screen.getByRole('button', { name: SYNC_COPY.review.discard })).toBeDisabled()
      vi.mocked(syncApi.getNodeReview).mockResolvedValue(review({ state: 'applied' }))

      graphChanged()

      await waitFor(() => expect(screen.queryByText(SYNC_COPY.review.title)).toBeNull())
      expect(syncApi.getNodeReview).toHaveBeenCalledTimes(3)
    }
  )

  it.each(UNCLEAR)(
    'drops the follow after %s when the read at once is refused too: Apply is offered again',
    async (_, error) => {
      await applyRejected(error, new Error(BUSY))

      await waitFor(() => expect(syncApi.getNodeReview).toHaveBeenCalledTimes(2))
      await waitFor(async () => expect(await applyButton()).toBeEnabled())
      expect(discardButton()).toBeEnabled()
      expect(screen.getByText(SYNC_COPY.review.title)).toBeInTheDocument()
      expect(screen.getByRole('alert')).toHaveTextContent(BUSY)
    }
  )

  it.each(UNCLEAR)(
    'keeps following after %s once a read found the Apply running, though a later read fails',
    async (_, error) => {
      await applyRejected(error, readyApplying('running'))
      await waitFor(() => expect(syncApi.getNodeReview).toHaveBeenCalledTimes(2))
      vi.mocked(syncApi.getNodeReview).mockRejectedValueOnce(new Error(BUSY))

      graphChanged()

      await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(BUSY))
      await act(async () => undefined)
      expect(await applyButton()).toBeDisabled()
      expect(discardButton()).toBeDisabled()
      vi.mocked(syncApi.getNodeReview).mockResolvedValue(review({ state: 'applied' }))
      graphChanged()
      await waitFor(() => expect(screen.queryByText(SYNC_COPY.review.title)).toBeNull())
      expect(syncApi.getNodeReview).toHaveBeenCalledTimes(4)
    }
  )

  it('goes straight to the refusal on a 4xx: Apply stays offered and nothing is followed', async () => {
    await applyRejected(new ApiError(409, 'review_not_ready', 'The review is not ready.'))

    expect(await screen.findByRole('alert')).toHaveTextContent('The review is not ready.')
    await waitFor(async () => expect(await applyButton()).toBeEnabled())

    graphChanged()

    await act(async () => undefined)
    expect(syncApi.getNodeReview).toHaveBeenCalledTimes(1)
  })
})

describe('useNodeReview after a refused read', () => {
  it('keeps following an Apply its 202 confirmed: Apply and Discard still wait', async () => {
    await applied()
    vi.mocked(syncApi.getNodeReview).mockRejectedValueOnce(new Error(BUSY))

    graphChanged()

    expect(await screen.findByRole('alert')).toHaveTextContent(BUSY)
    await act(async () => undefined)
    expect(await applyButton()).toBeDisabled()
    expect(discardButton()).toBeDisabled()
  })

  it('clears the alert when the next read says the Apply landed: the panel draws nothing', async () => {
    await applied()
    vi.mocked(syncApi.getNodeReview).mockRejectedValueOnce(new Error('The server is busy.'))
    graphChanged()
    expect(await screen.findByRole('alert')).toHaveTextContent('The server is busy.')
    vi.mocked(syncApi.getNodeReview).mockResolvedValue(review({ state: 'applied' }))

    graphChanged()

    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull())
    expect(screen.queryByText(SYNC_COPY.review.title)).toBeNull()
    expect(document.querySelector('.sync-review')).toBeNull()
  })

  it('clears the alert when the next read shows the ready review', async () => {
    vi.mocked(syncApi.getNodeReview).mockRejectedValueOnce(new Error('The server is busy.'))
    render(<Harness data={section()} />)
    fireEvent.click(reviewButton())
    expect(await screen.findByRole('alert')).toHaveTextContent('The server is busy.')
    vi.mocked(syncApi.getNodeReview).mockResolvedValue(ready())

    graphChanged()

    expect(await screen.findByText(SYNC_COPY.review.title)).toBeInTheDocument()
    expect(screen.queryByRole('alert')).toBeNull()
  })
})
