// SOLUSDEV-330 P8-33: the Sync section (spec 1.22, 1.24; docs/wireflows/workspace.md "Sync
// section"): the status, the change chip, the button, the policy radio with its unit line, the
// cost box only for a metered source, the owner line, Used by, a refusal in the panel's slot.
// Built against the spec's literals with the client mocked (the routes land with P8-29). Names
// are ingested text and render as text.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import { useLiveRevisionStore } from '../../../store/liveRevisionStore'
import { findingsLiveKey } from '../useFindings'
import * as syncApi from './syncApi'
import type { SyncCost, SyncSectionData } from './syncApi'
import { SYNC_COPY } from './syncCopy.constants'
import { SyncSection } from './SyncSection'

vi.mock('./syncApi', () => ({
  getSyncSection: vi.fn(),
  postNodeSync: vi.fn(),
  putSyncPolicy: vi.fn(),
  postNodeReview: vi.fn(),
  getNodeReview: vi.fn(),
  applyNodeReview: vi.fn()
}))

const ENTITY = '00000000-0000-4000-8000-000000000001'
const SOURCE = '00000000-0000-4000-8000-000000000002'
const PART = '00000000-0000-4000-8000-000000000003'
const BROKEN = '00000000-0000-4000-8000-000000000004'
const JOB = '00000000-0000-4000-8000-000000000005'
const MINUTE = 60_000
const HOUR = 60 * MINUTE
const DAY = 24 * HOUR

const ago = (ms: number): string => new Date(Date.now() - ms - 1000).toISOString()

const cost = (over: Partial<SyncCost> = {}): SyncCost => ({
  estimate: 14,
  used: 212,
  allowance: 2500,
  band: 'ok',
  notices_free: true,
  counted: true,
  ...over
})

/** A free document unit, synced three days ago, no mark, nothing using it. */
const section = (over: Partial<SyncSectionData> = {}): SyncSectionData => ({
  entity_id: ENTITY,
  source_id: SOURCE,
  source_name: 'Arm CAD',
  provider_label: 'CadHost',
  unit: { key: 'doc1', scope: 'document', label: 'Arm assembly' },
  synced_at: ago(3 * DAY),
  checked: false,
  commit: null,
  source_changed: null,
  sync_policy: 'tell_me',
  policy_default: true,
  cost: null,
  can_spend: true,
  owner_name: null,
  spend_refusal: null,
  used_by: { twin: false, parts: [], more: 0 },
  review_id: null,
  ...over
})

async function shown(over: Partial<SyncSectionData> = {}): Promise<HTMLElement> {
  vi.mocked(syncApi.getSyncSection).mockResolvedValue(section(over))
  render(<SyncSection projectId="p1" entityId={ENTITY} />)
  return screen.findByRole('region', { name: 'Sync' })
}

beforeEach(() => {
  vi.mocked(syncApi.getSyncSection).mockResolvedValue(section())
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('SyncSection status and change chip', () => {
  it('reads `Synced 3 days ago` with the --ok dot', async () => {
    const region = await shown()

    const status = await screen.findByText('Synced 3 days ago')
    expect(region).toContainElement(status)
    expect(region.querySelector('.sync-dot')).not.toBeNull()
  })

  it('reads `Checked …` after a skip, and a git source adds its commit', async () => {
    await shown({ checked: true, synced_at: ago(2 * HOUR), commit: 'abc1234' })

    expect(await screen.findByText('Checked 2 h ago · abc1234')).toBeInTheDocument()
  })

  it('shows the change chip with how it was noticed', async () => {
    await shown({ source_changed: { at: ago(HOUR), via: 'webhook', verified: true, parts: 2 } })

    expect(await screen.findByText('Source changed · 2 parts')).toBeInTheDocument()
    expect(screen.getByText('noticed 1 h ago · webhook')).toBeInTheDocument()
  })

  it('says `not verified` for a companion mark, and `Source changed` with no parts', async () => {
    await shown({
      source_changed: { at: ago(5 * MINUTE), via: 'companion', verified: false, parts: 0 }
    })

    expect(await screen.findByText(SYNC_COPY.changedNoParts)).toBeInTheDocument()
    expect(
      screen.getByText('noticed 5 min ago · your computer reported a change · not verified')
    ).toBeInTheDocument()
  })

  it('draws no chip with no mark, and nothing at all with no section', async () => {
    vi.mocked(syncApi.getSyncSection).mockRejectedValue(new ApiError(404, 'not_found', 'x'))
    const { container } = render(<SyncSection projectId="p1" entityId={ENTITY} />)

    await waitFor(() => expect(syncApi.getSyncSection).toHaveBeenCalled())
    expect(container).toBeEmptyDOMElement()
  })
})

describe('SyncSection policy', () => {
  it('is a radio with the unit line and `default` on the default', async () => {
    await shown()

    const tell = await screen.findByRole('radio', { name: /Tell me, and wait/ })
    expect(tell).toBeChecked()
    expect(tell.closest('label')).toHaveTextContent('default')
    expect(screen.getByRole('radio', { name: SYNC_COPY.policy.nothing })).not.toBeChecked()
    expect(screen.getByText('Applies to all of Arm assembly')).toBeInTheDocument()
  })

  it('reads `Applies to the whole source` for a whole-source unit', async () => {
    await shown({ unit: { key: '', scope: 'source', label: 'firmware' } })

    expect(await screen.findByText(SYNC_COPY.appliesSource)).toBeInTheDocument()
  })

  it('writes the chosen policy', async () => {
    vi.mocked(syncApi.putSyncPolicy).mockResolvedValue({ policy: 'nothing', policy_default: false })
    await shown()

    fireEvent.click(await screen.findByRole('radio', { name: SYNC_COPY.policy.nothing }))

    await waitFor(() =>
      expect(screen.getByRole('radio', { name: SYNC_COPY.policy.nothing })).toBeChecked()
    )
    expect(syncApi.putSyncPolicy).toHaveBeenCalledWith('p1', SOURCE, 'doc1', 'nothing')
  })
})

// A12: the line is drawn from `spend_refusal`, the server's reason, never guessed from `owner_name`.
describe('SyncSection owner line', () => {
  it('disables `automatic` on a metered source you may not spend, with the owner line', async () => {
    await shown({
      cost: cost(),
      can_spend: false,
      owner_name: 'Ana <b>',
      spend_refusal: 'not_owner'
    })

    expect(await screen.findByRole('radio', { name: SYNC_COPY.policy.automatic })).toBeDisabled()
    expect(screen.getByRole('radio', { name: /Tell me/ })).toBeEnabled()
    expect(
      screen.getByText("Uses Ana <b>'s CadHost account. Ask them to sync.")
    ).toBeInTheDocument()
    expect(screen.queryByText(SYNC_COPY.olderConnection)).toBeNull()
  })

  it('reads the older-connection line only for a legacy grant', async () => {
    await shown({
      cost: cost(),
      can_spend: false,
      owner_name: null,
      spend_refusal: 'older_connection'
    })

    expect(await screen.findByText(SYNC_COPY.olderConnection)).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: SYNC_COPY.policy.automatic })).toBeDisabled()
    expect(screen.queryByText(/account\. Ask them to sync\./)).toBeNull()
  })

  // A12: a viewer, a source that is not connected, a revision view, and a server that does not
  // say why: `automatic` stays locked, and no owner or older-connection line is drawn (a wrong
  // line is worse than none).
  it.each([['role'], ['not_connected'], ['revision'], [null]] as const)(
    'draws no owner or older-connection line for the refusal %s',
    async (refusal) => {
      await shown({ cost: cost(), can_spend: false, owner_name: null, spend_refusal: refusal })

      expect(await screen.findByRole('radio', { name: SYNC_COPY.policy.automatic })).toBeDisabled()
      expect(screen.queryByText(SYNC_COPY.olderConnection)).toBeNull()
      expect(screen.queryByText(/account\. Ask them to sync\./)).toBeNull()
    }
  )

  it('draws no owner line for a named owner when the server does not say `not_owner`', async () => {
    await shown({ cost: cost(), can_spend: false, owner_name: 'Ana', spend_refusal: 'role' })

    expect(await screen.findByRole('radio', { name: SYNC_COPY.policy.automatic })).toBeDisabled()
    expect(screen.queryByText("Uses Ana's CadHost account. Ask them to sync.")).toBeNull()
  })

  it('leaves `automatic` open on a free source', async () => {
    await shown({ can_spend: false })

    expect(await screen.findByRole('radio', { name: SYNC_COPY.policy.automatic })).toBeEnabled()
    expect(screen.queryByText(SYNC_COPY.olderConnection)).toBeNull()
  })
})

describe('SyncSection cost box', () => {
  it('is drawn only when `cost` is present', async () => {
    await shown()

    await screen.findByText('Synced 3 days ago')
    expect(screen.queryByText(/API calls/)).toBeNull()
  })

  it('reads the estimate, the counter and free notices', async () => {
    await shown({ cost: cost() })

    expect(
      await screen.findByText(
        'Syncing this node takes up to 14 CadHost API calls (fewer when parts are unchanged).'
      )
    ).toBeInTheDocument()
    expect(screen.getByText('212 of 2500 used this year.')).toBeInTheDocument()
    expect(screen.getByText(SYNC_COPY.noticesFree)).toBeInTheDocument()
    expect(screen.queryByText(SYNC_COPY.notCounted)).toBeNull()
  })

  it('reads with no double space when the provider word is absent', async () => {
    await shown({ cost: cost(), provider_label: null })

    expect(
      await screen.findByText(
        'Syncing this node takes up to 14 API calls (fewer when parts are unchanged).'
      )
    ).toBeInTheDocument()
  })

  it('reads probes, not counted, and degraded', async () => {
    await shown({
      cost: cost({
        notices_free: false,
        counted: false,
        used: null,
        allowance: null,
        band: 'degraded'
      })
    })

    expect(await screen.findByText(SYNC_COPY.probes)).toBeInTheDocument()
    expect(screen.getByText(SYNC_COPY.notCounted)).toBeInTheDocument()
    expect(screen.getByText(SYNC_COPY.degraded)).toBeInTheDocument()
    expect(screen.queryByText(/used this year/)).toBeNull()
  })

  it('reads exhausted', async () => {
    await shown({ cost: cost({ band: 'exhausted' }) })

    expect(await screen.findByText(SYNC_COPY.exhausted)).toBeInTheDocument()
    expect(screen.queryByText(SYNC_COPY.degraded)).toBeNull()
  })
})

describe('SyncSection sync button', () => {
  it('posts `Sync this node` once and shows the job state', async () => {
    vi.mocked(syncApi.postNodeSync).mockResolvedValue({
      job_id: JOB,
      unit_key: 'doc1',
      status: 'queued'
    })
    await shown()
    const button = await screen.findByRole('button', { name: SYNC_COPY.syncNode })

    fireEvent.click(button)
    fireEvent.click(button)

    expect(await screen.findByText('queued')).toBeInTheDocument()
    expect(button).toBeDisabled()
    expect(syncApi.postNodeSync).toHaveBeenCalledTimes(1)
    expect(syncApi.postNodeSync).toHaveBeenCalledWith('p1', ENTITY, 'unit')
  })

  it('reads `This source syncs as a whole.` and syncs the whole source', async () => {
    vi.mocked(syncApi.postNodeSync).mockResolvedValue({
      job_id: JOB,
      unit_key: '',
      status: 'queued'
    })
    await shown({ unit: { key: '', scope: 'source', label: 'firmware' } })

    expect(await screen.findByText(SYNC_COPY.wholeSource)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: SYNC_COPY.syncNode })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: SYNC_COPY.syncSource }))

    await waitFor(() => expect(syncApi.postNodeSync).toHaveBeenCalledWith('p1', ENTITY, 'source'))
  })

  it("shows a refusal's message in the panel's slot", async () => {
    vi.mocked(syncApi.postNodeSync).mockRejectedValue(
      new ApiError(409, 'quota_exhausted', 'The API call allowance is used up; this sync waits.')
    )
    await shown()

    fireEvent.click(await screen.findByRole('button', { name: SYNC_COPY.syncNode }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'The API call allowance is used up; this sync waits.'
    )
  })

  it('mounts `[Review changes]` beside the sync button, and Review opens its panel there', async () => {
    vi.mocked(syncApi.postNodeReview).mockResolvedValue({ review_id: JOB, state: 'queued' })
    vi.mocked(syncApi.getNodeReview).mockResolvedValue({
      review_id: JOB,
      state: 'running',
      entity_id: ENTITY,
      unit_key: 'doc1',
      expires_at: null,
      calls: null,
      reason: null,
      changes: null,
      apply: null
    })
    const region = await shown({ cost: cost() })
    const review = await screen.findByRole('button', { name: SYNC_COPY.reviewChanges })
    expect(review.closest('.sync-buttons')).toContainElement(
      screen.getByRole('button', { name: SYNC_COPY.syncNode })
    )

    fireEvent.click(review)

    expect(await screen.findByText('Fetching: up to 14 calls')).toBeInTheDocument()
    expect(region.querySelector('.sync-actions')).toContainElement(
      screen.getByText('Fetching: up to 14 calls')
    )
    expect(syncApi.postNodeReview).toHaveBeenCalledWith('p1', ENTITY)
  })
})

describe('SyncSection when a re-read fails', () => {
  it('keeps the section and an open review when a re-read fails, marked as not current', async () => {
    vi.mocked(syncApi.postNodeReview).mockResolvedValue({ review_id: JOB, state: 'queued' })
    vi.mocked(syncApi.getNodeReview).mockResolvedValue({
      review_id: JOB,
      state: 'running',
      entity_id: ENTITY,
      unit_key: 'doc1',
      expires_at: null,
      calls: null,
      reason: null,
      changes: null,
      apply: null
    })
    await shown({ cost: cost() })
    fireEvent.click(await screen.findByRole('button', { name: SYNC_COPY.reviewChanges }))
    await screen.findByText('Fetching: up to 14 calls')
    vi.mocked(syncApi.getSyncSection).mockRejectedValue(new ApiError(503, 'unavailable', 'x'))

    act(() => useLiveRevisionStore.getState().bump([findingsLiveKey('p1')]))

    expect(await screen.findByText(SYNC_COPY.notCurrent)).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Sync' })).toBeInTheDocument()
    expect(screen.getByText('Fetching: up to 14 calls')).toBeInTheDocument()
    expect(syncApi.postNodeReview).toHaveBeenCalledTimes(1)
  })
})

describe('SyncSection follows the design (spec B2)', () => {
  it('draws [Sync this node] as the primary button, and [Review changes] as a secondary one', async () => {
    await shown()

    const sync = await screen.findByRole('button', { name: SYNC_COPY.syncNode })
    expect(sync.style.background).toBe('var(--acc)')
    const review = screen.getByRole('button', { name: SYNC_COPY.reviewChanges })
    expect(review.style.background).toBe('var(--sur2)')
  })

  it('draws the cost box on --bg with a --bd border and radius 4, and the radios in --acc', async () => {
    await shown({ cost: cost() })

    const box = (await screen.findByText(SYNC_COPY.noticesFree)).closest(
      '.sync-cost'
    ) as HTMLElement
    expect(box.style.background).toBe('var(--bg)')
    expect(box.style.border).toBe('1px solid var(--bd)')
    expect(box.style.borderRadius).toBe('4px')
    const radio = screen.getByRole('radio', { name: SYNC_COPY.policy.nothing })
    expect(radio.style.accentColor).toBe('var(--acc)')
  })
})

describe('SyncSection used by', () => {
  it('draws the twin chip in --acc, every part, and the line', async () => {
    await shown({
      used_by: {
        twin: true,
        parts: [
          { id: PART, name: 'shoulder_link', link: 'live' },
          { id: BROKEN, name: 'forearm', link: 'broken' }
        ],
        more: 0
      }
    })

    const twin = await screen.findByText(SYNC_COPY.twinChip)
    expect(twin).toHaveClass('sync-chip-twin')
    expect(screen.getByText('shoulder_link')).toBeInTheDocument()
    expect(screen.getByText('forearm')).toHaveAttribute('data-link', 'broken')
    expect(screen.getByText(SYNC_COPY.usedByLine)).toBeInTheDocument()
  })

  it('is not drawn when nothing uses the node', async () => {
    await shown()

    await screen.findByText('Synced 3 days ago')
    expect(screen.queryByText(SYNC_COPY.usedBy)).toBeNull()
  })

  it('says how many more it holds past the listed parts', async () => {
    await shown({
      used_by: { twin: false, parts: [{ id: PART, name: 'a', link: 'live' }], more: 3 }
    })

    expect(await screen.findByText('and 3 more in the Workspace')).toBeInTheDocument()
  })

  it('renders names as text, never markup', async () => {
    const hostile = '<img src=x onerror=alert(1)>'
    const region = await shown({
      unit: { key: 'doc1', scope: 'document', label: hostile },
      used_by: { twin: false, parts: [{ id: PART, name: hostile, link: 'live' }], more: 0 }
    })

    expect(await screen.findByText(hostile)).toBeInTheDocument()
    expect(screen.getByText(`Applies to all of ${hostile}`)).toBeInTheDocument()
    expect(region.querySelector('img')).toBeNull()
  })
})
