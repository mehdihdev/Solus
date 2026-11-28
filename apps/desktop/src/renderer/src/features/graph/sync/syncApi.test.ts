// SOLUSDEV-330 P8-33: the Sync section's client (spec 1.22, 1.24; docs/api/workspace.md "Sync per
// node"). Each call's path and body, and the strict decoders: an unknown key or word, a list past
// its bound or a value outside its type refuses the whole answer. The routes are built against
// the spec's literals (P8-29 lands them later); the client is mocked.
import { describe, expect, it, vi } from 'vitest'
import type { ApiClient } from '../../../lib/api/client'
import {
  applyNodeReview,
  decodeNodeReview,
  decodeSyncMarks,
  decodeSyncSection,
  getNodeReview,
  getSyncMarks,
  getSyncSection,
  postNodeReview,
  postNodeSync,
  putSyncPolicy
} from './syncApi'

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const ENTITY = uuid(1)
const SOURCE = uuid(2)
const PART = uuid(3)
const REVIEW = uuid(4)
const JOB = uuid(5)
const AT = '2026-11-20T10:00:00Z'

type Wire = Record<string, unknown>

/** A `SyncSectionOut` of a metered CAD document, every field present (1.22). */
const wireSection = (): Wire => ({
  entity_id: ENTITY,
  source_id: SOURCE,
  source_name: 'Arm CAD',
  provider_label: 'CadHost',
  unit: { key: 'd0c0000000000000000000aa', scope: 'document', label: 'Arm assembly' },
  synced_at: AT,
  checked: false,
  commit: null,
  source_changed: { at: AT, via: 'webhook', verified: true, parts: 2 },
  sync_policy: 'tell_me',
  policy_default: true,
  cost: {
    estimate: 14,
    used: 212,
    allowance: 2500,
    band: 'ok',
    notices_free: true,
    counted: true
  },
  can_spend: true,
  owner_name: null,
  spend_refusal: null,
  used_by: { twin: true, parts: [{ id: PART, name: 'shoulder_link', link: 'live' }], more: 0 },
  review_id: null
})

const wireReview = (): Wire => ({
  review_id: REVIEW,
  state: 'ready',
  entity_id: ENTITY,
  unit_key: 'd0c0000000000000000000aa',
  expires_at: AT,
  calls: 9,
  reason: null,
  changes: {
    used_by: [{ id: PART, name: 'shoulder_link', change: 'geometry' }],
    created: 1,
    updated: 2,
    deleted: 0,
    relations_changed: 3
  },
  apply: null
})

type FakeClient = ApiClient & { request: ReturnType<typeof vi.fn> }

function fakeClient(answer: unknown): FakeClient {
  return { request: vi.fn(async () => answer), requestPage: vi.fn() } as unknown as FakeClient
}

describe('the sync section read', () => {
  it('reads GET /entities/{id}/sync and decodes the whole answer', async () => {
    const client = fakeClient(wireSection())

    const section = await getSyncSection('p 1', ENTITY, client)

    expect(client.request).toHaveBeenCalledWith(`/projects/p%201/entities/${ENTITY}/sync`)
    expect(section).toEqual(wireSection())
  })

  it('accepts a free whole source: no cost, no provider, a commit', () => {
    const free = {
      ...wireSection(),
      provider_label: null,
      unit: { key: '', scope: 'source', label: 'firmware' },
      commit: 'abc1234',
      source_changed: null,
      cost: null,
      sync_policy: 'automatic'
    }

    expect(decodeSyncSection(free).cost).toBeNull()
  })

  it.each([
    ['an unknown key', { ...wireSection(), extra: 1 }],
    ['an unknown policy word', { ...wireSection(), sync_policy: 'always' }],
    [
      'an unknown via word',
      { ...wireSection(), source_changed: { at: AT, via: 'email', verified: true, parts: 0 } }
    ],
    ['an unknown scope', { ...wireSection(), unit: { key: '', scope: 'part', label: 'x' } }],
    [
      'a whole-source scope with a key',
      { ...wireSection(), unit: { key: 'd', scope: 'source', label: 'x' } }
    ],
    [
      'a document scope with no key',
      { ...wireSection(), unit: { key: '', scope: 'document', label: 'x' } }
    ],
    [
      'an unknown band',
      { ...wireSection(), cost: { ...(wireSection().cost as Wire), band: 'red' } }
    ],
    [
      'a negative estimate',
      { ...wireSection(), cost: { ...(wireSection().cost as Wire), estimate: -1 } }
    ],
    ['a commit past 12', { ...wireSection(), commit: 'abcdef0123456' }],
    ['a provider past 64', { ...wireSection(), provider_label: 'x'.repeat(65) }],
    ['an owner past 80', { ...wireSection(), owner_name: 'x'.repeat(81) }],
    ['a source name past 160', { ...wireSection(), source_name: 'x'.repeat(161) }],
    [
      'an unknown link state',
      {
        ...wireSection(),
        used_by: { twin: false, parts: [{ id: PART, name: 'a', link: 'gone' }], more: 0 }
      }
    ],
    [
      'used-by past 64',
      {
        ...wireSection(),
        used_by: {
          twin: false,
          parts: Array.from({ length: 65 }, () => ({ id: PART, name: 'a', link: 'live' })),
          more: 0
        }
      }
    ],
    ['a time that is not one', { ...wireSection(), synced_at: 'yesterday' }],
    ['a missing field', { ...wireSection(), review_id: undefined }]
  ])('refuses %s', (_label, wire) => {
    expect(() => decodeSyncSection(wire)).toThrow(/Invalid sync/)
  })
})

// A12: why `can_spend` is false. A server from before P8-29 sends no key: it reads null.
describe('the spend refusal', () => {
  it('reads an absent `spend_refusal` as null', () => {
    const older = Object.fromEntries(
      Object.entries(wireSection()).filter(([key]) => key !== 'spend_refusal')
    )

    expect(decodeSyncSection(older).spend_refusal).toBeNull()
  })

  it.each([['not_owner'], ['older_connection'], ['role'], ['not_connected'], ['revision']])(
    'reads the spend refusal %s',
    (word) => {
      const wire = { ...wireSection(), can_spend: false, spend_refusal: word }

      expect(decodeSyncSection(wire).spend_refusal).toBe(word)
    }
  )

  it.each([
    ['an unknown word', 'banned'],
    ['a value that is not a word', 1]
  ])('refuses %s', (_label, word) => {
    const wire = { ...wireSection(), can_spend: false, spend_refusal: word }

    expect(() => decodeSyncSection(wire)).toThrow(/Invalid sync/)
  })
})

describe('the sync marks read', () => {
  const marks = (): Wire => ({
    units: [{ source_id: SOURCE, unit_key: '', at: AT, via: 'push', policy: 'tell_me' }],
    entity_ids: [ENTITY],
    more: false
  })

  it('reads GET /sources/sync-marks', async () => {
    const client = fakeClient(marks())

    expect(await getSyncMarks('p', client)).toEqual(marks())
    expect(client.request).toHaveBeenCalledWith('/projects/p/sources/sync-marks')
  })

  it.each([
    ['an unknown key', { ...marks(), extra: true }],
    [
      'an unknown via word',
      {
        ...marks(),
        units: [{ source_id: SOURCE, unit_key: '', at: AT, via: 'x', policy: 'tell_me' }]
      }
    ],
    ['an id that is not one', { ...marks(), entity_ids: ['nope'] }],
    ['entity ids past 4096', { ...marks(), entity_ids: Array.from({ length: 4097 }, () => ENTITY) }]
  ])('refuses %s', (_label, wire) => {
    expect(() => decodeSyncMarks(wire)).toThrow(/Invalid sync/)
  })
})

describe('the writes', () => {
  it('PUTs a document unit policy', async () => {
    const client = fakeClient({ policy: 'nothing', policy_default: false })

    const answer = await putSyncPolicy('p', SOURCE, 'doc/1', 'nothing', client)

    expect(answer).toEqual({ policy: 'nothing', policy_default: false })
    expect(client.request).toHaveBeenCalledWith(
      `/projects/p/sources/${SOURCE}/sync-units/doc%2F1/policy`,
      { method: 'PUT', body: { policy: 'nothing' } }
    )
  })

  it('writes the whole-source unit as "-" in the path', async () => {
    const client = fakeClient({ policy: 'automatic', policy_default: false })

    await putSyncPolicy('p', SOURCE, '', 'automatic', client)

    expect(client.request).toHaveBeenCalledWith(
      `/projects/p/sources/${SOURCE}/sync-units/-/policy`,
      { method: 'PUT', body: { policy: 'automatic' } }
    )
  })

  it('refuses a policy answer with an unknown word', async () => {
    const client = fakeClient({ policy: 'sometimes', policy_default: false })

    await expect(putSyncPolicy('p', SOURCE, '', 'nothing', client)).rejects.toThrow(/Invalid sync/)
  })

  it('POSTs a node sync with its scope', async () => {
    const client = fakeClient({ job_id: JOB, unit_key: 'd', status: 'queued' })

    const job = await postNodeSync('p', ENTITY, 'unit', client)

    expect(job).toEqual({ job_id: JOB, unit_key: 'd', status: 'queued' })
    expect(client.request).toHaveBeenCalledWith(`/projects/p/entities/${ENTITY}/sync`, {
      method: 'POST',
      body: { scope: 'unit' }
    })
  })

  it('refuses a node sync answer that is not queued', async () => {
    const client = fakeClient({ job_id: JOB, unit_key: '', status: 'done' })

    await expect(postNodeSync('p', ENTITY, 'source', client)).rejects.toThrow(/Invalid sync/)
  })

  it('POSTs a review and reads the queued id', async () => {
    const client = fakeClient({ review_id: REVIEW, state: 'queued' })

    expect(await postNodeReview('p', ENTITY, client)).toEqual({
      review_id: REVIEW,
      state: 'queued'
    })
    expect(client.request).toHaveBeenCalledWith(`/projects/p/entities/${ENTITY}/sync/review`, {
      method: 'POST'
    })
  })

  it('reads a review and applies it', async () => {
    const read = fakeClient(wireReview())
    const apply = fakeClient({ job_id: JOB })

    expect(await getNodeReview('p', REVIEW, read)).toEqual(wireReview())
    expect(read.request).toHaveBeenCalledWith(`/projects/p/sync-reviews/${REVIEW}`)
    expect(await applyNodeReview('p', REVIEW, apply)).toEqual({ job_id: JOB })
    expect(apply.request).toHaveBeenCalledWith(`/projects/p/sync-reviews/${REVIEW}/apply`, {
      method: 'POST'
    })
  })
})

describe('the review decoder', () => {
  it('accepts a queued review with no changes yet', () => {
    const queued = {
      ...wireReview(),
      state: 'queued',
      expires_at: null,
      calls: null,
      changes: null
    }

    expect(decodeNodeReview(queued).changes).toBeNull()
  })

  it('reads the newest Apply of the review', () => {
    const apply = { job_id: JOB, state: 'failed', reason: 'sync_error' }

    expect(decodeNodeReview({ ...wireReview(), apply }).apply).toEqual(apply)
  })

  it.each([
    ['absent (a server before it)', undefined],
    ['an unknown state', { job_id: JOB, state: 'paused', reason: null }],
    ['an unknown key', { job_id: JOB, state: 'running', reason: null, x: 1 }],
    ['not an object', 'running']
  ])('drops an apply that is %s, never refusing the review', (_label, apply) => {
    const decoded = decodeNodeReview({ ...wireReview(), apply })

    expect(decoded.apply).toBeNull()
    expect(decoded.state).toBe('ready')
  })

  it.each([
    ['an unknown state', { ...wireReview(), state: 'paused' }],
    [
      'an unknown change word',
      {
        ...wireReview(),
        changes: {
          ...(wireReview().changes as Wire),
          used_by: [{ id: PART, name: 'a', change: 'exploded' }]
        }
      }
    ],
    [
      'an unknown key in changes',
      { ...wireReview(), changes: { ...(wireReview().changes as Wire), x: 1 } }
    ],
    ['a negative count', { ...wireReview(), calls: -2 }]
  ])('refuses %s', (_label, wire) => {
    expect(() => decodeNodeReview(wire)).toThrow(/Invalid sync/)
  })
})
