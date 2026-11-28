/**
 * The Sync section's client (SOLUSDEV-330 P8-33, spec 1.22 and 1.24; docs/api/workspace.md "Sync
 * per node"): the section read, the marks read, the policy, a node sync, and a review (start, read,
 * apply). Every answer is decoded strictly (the style of `bench/twin/twinApi.ts`): an unknown key
 * or word, a list past its bound or a value outside its type refuses the whole answer. Names in an
 * answer are ingested text: the section renders them as React text only.
 */
import { api, type ApiClient } from '../../../lib/api/client'
import { benchWire, type WireCheck } from '../../bench/data/benchPartViewsApi'
import type { CadLinkState } from '../../bench/twin/twin.types'

const { text, count, flag, nullable, oneOf, uuid, instant, array, shape } = benchWire

export type SyncPolicy = 'tell_me' | 'automatic' | 'nothing'
export type NoticeVia = 'webhook' | 'push' | 'companion' | 'sweep'
export type UnitScope = 'document' | 'source'
export type SyncScope = 'unit' | 'source'
export type QuotaBand = 'ok' | 'degraded' | 'exhausted'
export type ReviewState = 'queued' | 'running' | 'ready' | 'failed' | 'expired' | 'applied'
export type ReviewChange = 'added' | 'renamed' | 'moved' | 'geometry' | 'removed' | 'unchanged'
/** Why `can_spend` is false (A12, `may_spend`'s branches); null when it is true or unsaid. */
export type SpendRefusal = 'not_owner' | 'older_connection' | 'role' | 'not_connected' | 'revision'

export interface SyncCost {
  estimate: number
  used: number | null
  allowance: number | null
  band: QuotaBand
  notices_free: boolean
  counted: boolean
}

export interface SyncUsedByPart {
  id: string
  name: string
  link: CadLinkState
}

/** `SyncSectionOut` (1.22), as the server dumps it. */
export interface SyncSectionData {
  entity_id: string
  source_id: string
  source_name: string
  /** The connector's display word (data, never a literal in the renderer); null without one. */
  provider_label: string | null
  unit: { key: string; scope: UnitScope; label: string }
  synced_at: string | null
  checked: boolean
  commit: string | null
  source_changed: { at: string; via: NoticeVia; verified: boolean; parts: number } | null
  sync_policy: SyncPolicy
  policy_default: boolean
  cost: SyncCost | null
  can_spend: boolean
  owner_name: string | null
  /** Absent on a server before P8-29: the decoder reads it as null (optional here only so a
   *  section built by hand without it still types; absent and null draw the same). */
  spend_refusal?: SpendRefusal | null
  used_by: { twin: boolean; parts: SyncUsedByPart[]; more: number }
  review_id: string | null
}

export interface SyncMarks {
  units: { source_id: string; unit_key: string; at: string; via: NoticeVia; policy: SyncPolicy }[]
  entity_ids: string[]
  more: boolean
}

export interface SyncPolicyAnswer {
  policy: SyncPolicy
  policy_default: false
}

export interface NodeSyncJob {
  job_id: string
  unit_key: string
  status: 'queued'
}

export interface NodeReviewStarted {
  review_id: string
  state: 'queued'
}

/** `ReviewOut` (1.22). */
export interface NodeReview {
  review_id: string
  state: ReviewState
  entity_id: string
  unit_key: string
  expires_at: string | null
  calls: number | null
  reason: string | null
  changes: {
    used_by: { id: string; name: string; change: ReviewChange }[]
    created: number
    updated: number
    deleted: number
    relations_changed: number
  } | null
  /** The review's newest Apply; null when it has none (or the answer's value was not one). */
  apply: ReviewApply | null
}

export type ApplyJobState = 'queued' | 'running' | 'succeeded' | 'failed'
/** `ReviewApplyJobOut`: a failed Apply's `reason` is its job's code (`review_stale`, ...). */
export interface ReviewApply {
  job_id: string
  state: ApplyJobState
  reason: string | null
}

// The bounds of spec 1.18 and 1.22, as the server holds them.
const NAME_MAX = 160
const PROVIDER_MAX = 64
const UNIT_KEY_MAX = 64
const COMMIT_MAX = 12
const OWNER_MAX = 80
const REASON_MAX = 64
const USED_BY_MAX = 64
const MARKS_MAX_UNITS = 256
const MARKS_MAX_ENTITIES = 4096
/** The unit of a source with no smaller unit, and how a route path writes it. */
const WHOLE_SOURCE_KEY = ''
const WHOLE_SOURCE_PATH = '-'

const POLICIES = ['tell_me', 'automatic', 'nothing'] as const
const VIAS = ['webhook', 'push', 'companion', 'sweep'] as const
const REVIEW_STATES = ['queued', 'running', 'ready', 'failed', 'expired', 'applied'] as const
const APPLY_JOB_STATES = ['queued', 'running', 'succeeded', 'failed'] as const
const CHANGES = ['added', 'renamed', 'moved', 'geometry', 'removed', 'unchanged'] as const
const SPEND_REFUSALS = [
  'not_owner',
  'older_connection',
  'role',
  'not_connected',
  'revision'
] as const

// ---- the checks (the wire, snake_case) --------------------------------------

const name = text(NAME_MAX, 0)
const unitKey = text(UNIT_KEY_MAX, 0)

const unitShape = shape({ key: unitKey, scope: oneOf('document', 'source'), label: name })
/** The whole-source unit exactly when its key is empty. */
const unitCheck: WireCheck = (value) => {
  if (!unitShape(value)) return false
  const unit = value as { key: string; scope: string }
  return (unit.scope === 'source') === (unit.key === WHOLE_SOURCE_KEY)
}
const sectionCheck = shape({
  entity_id: uuid,
  source_id: uuid,
  source_name: name,
  provider_label: nullable(text(PROVIDER_MAX)),
  unit: unitCheck,
  synced_at: nullable(instant),
  checked: flag,
  commit: nullable(text(COMMIT_MAX)),
  source_changed: nullable(
    shape({ at: instant, via: oneOf(...VIAS), verified: flag, parts: count })
  ),
  sync_policy: oneOf(...POLICIES),
  policy_default: flag,
  cost: nullable(
    shape({
      estimate: count,
      used: nullable(count),
      allowance: nullable(count),
      band: oneOf('ok', 'degraded', 'exhausted'),
      notices_free: flag,
      counted: flag
    })
  ),
  can_spend: flag,
  owner_name: nullable(text(OWNER_MAX)),
  spend_refusal: (value) => value === undefined || nullable(oneOf(...SPEND_REFUSALS))(value),
  used_by: shape({
    twin: flag,
    parts: array(USED_BY_MAX, shape({ id: uuid, name, link: oneOf('live', 'broken') })),
    more: count
  }),
  review_id: nullable(uuid)
})
const marksCheck = shape({
  units: array(
    MARKS_MAX_UNITS,
    shape({
      source_id: uuid,
      unit_key: unitKey,
      at: instant,
      via: oneOf(...VIAS),
      policy: oneOf(...POLICIES)
    })
  ),
  entity_ids: array(MARKS_MAX_ENTITIES, uuid),
  more: flag
})
const reviewCheck = shape({
  review_id: uuid,
  state: oneOf(...REVIEW_STATES),
  entity_id: uuid,
  unit_key: unitKey,
  expires_at: nullable(instant),
  calls: nullable(count),
  reason: nullable(text(REASON_MAX)),
  changes: nullable(
    shape({
      used_by: array(USED_BY_MAX, shape({ id: uuid, name, change: oneOf(...CHANGES) })),
      created: count,
      updated: count,
      deleted: count,
      relations_changed: count
    })
  ),
  apply: () => true // any value: `decodeNodeReview` keeps a valid one and drops the rest
})
const applyJobCheck = shape({
  job_id: uuid,
  state: oneOf(...APPLY_JOB_STATES),
  reason: nullable(text(REASON_MAX))
})
const policyCheck = shape({ policy: oneOf(...POLICIES), policy_default: oneOf(false) })
const jobCheck = shape({ job_id: uuid, unit_key: unitKey, status: oneOf('queued') })
const reviewStartedCheck = shape({ review_id: uuid, state: oneOf('queued') })
const applyCheck = shape({ job_id: uuid })

function invalid(what: string): never {
  throw new Error(`Invalid sync ${what}; the Workspace could not read it safely.`)
}

/** A checked answer, typed; anything else refuses the whole answer. */
const decoded =
  <T>(check: WireCheck, what: string) =>
  (raw: unknown): T =>
    check(raw) ? (raw as T) : invalid(what)

const decodeSectionWire = decoded<SyncSectionData>(sectionCheck, 'section')
/** The section; an absent `spend_refusal` (a server before P8-29) reads null. */
export const decodeSyncSection = (raw: unknown): SyncSectionData => {
  const section = decodeSectionWire(raw)
  return { ...section, spend_refusal: section.spend_refusal ?? null }
}
export const decodeSyncMarks = decoded<SyncMarks>(marksCheck, 'marks')
const decodeReviewWire = decoded<NodeReview>(reviewCheck, 'review')
/** The review; its `apply` kept only when valid (absent, an unknown word or key reads null). */
export const decodeNodeReview = (raw: unknown): NodeReview => {
  const review = decodeReviewWire(raw)
  return { ...review, apply: applyJobCheck(review.apply) ? review.apply : null }
}
const decodePolicy = decoded<SyncPolicyAnswer>(policyCheck, 'policy answer')
const decodeJob = decoded<NodeSyncJob>(jobCheck, 'job answer')
const decodeReviewStarted = decoded<NodeReviewStarted>(reviewStartedCheck, 'review answer')
const decodeApply = decoded<{ job_id: string }>(applyCheck, 'apply answer')

// ---- the calls -------------------------------------------------------------

const projectPath = (projectId: string): string => `/projects/${encodeURIComponent(projectId)}`
const entitySyncPath = (projectId: string, entityId: string): string =>
  `${projectPath(projectId)}/entities/${encodeURIComponent(entityId)}/sync`
const reviewPath = (projectId: string, reviewId: string): string =>
  `${projectPath(projectId)}/sync-reviews/${encodeURIComponent(reviewId)}`
const unitPath = (unit: string): string =>
  unit === WHOLE_SOURCE_KEY ? WHOLE_SOURCE_PATH : encodeURIComponent(unit)

/** `GET /entities/{id}/sync`: the node's Sync section; zero connector calls. */
export async function getSyncSection(
  projectId: string,
  entityId: string,
  client: ApiClient = api
): Promise<SyncSectionData> {
  return decodeSyncSection(await client.request<unknown>(entitySyncPath(projectId, entityId)))
}

/** `GET /sources/sync-marks`: the marked units and their visible entities (the canvas badges). */
export async function getSyncMarks(projectId: string, client: ApiClient = api): Promise<SyncMarks> {
  return decodeSyncMarks(
    await client.request<unknown>(`${projectPath(projectId)}/sources/sync-marks`)
  )
}

/** `PUT /sources/{id}/sync-units/{unit}/policy`; the whole-source unit is written `-`. */
export async function putSyncPolicy(
  projectId: string,
  sourceId: string,
  unit: string,
  policy: SyncPolicy,
  client: ApiClient = api
): Promise<SyncPolicyAnswer> {
  const path = `${projectPath(projectId)}/sources/${encodeURIComponent(sourceId)}/sync-units/${unitPath(unit)}/policy`
  return decodePolicy(await client.request<unknown>(path, { method: 'PUT', body: { policy } }))
}

/** `POST /entities/{id}/sync`: queues the node's unit (`unit`) or its whole source (`source`). */
export async function postNodeSync(
  projectId: string,
  entityId: string,
  scope: SyncScope,
  client: ApiClient = api
): Promise<NodeSyncJob> {
  return decodeJob(
    await client.request<unknown>(entitySyncPath(projectId, entityId), {
      method: 'POST',
      body: { scope }
    })
  )
}

/** `POST /entities/{id}/sync/review`: a staged sync (it spends the calls once). */
export async function postNodeReview(
  projectId: string,
  entityId: string,
  client: ApiClient = api
): Promise<NodeReviewStarted> {
  return decodeReviewStarted(
    await client.request<unknown>(`${entitySyncPath(projectId, entityId)}/review`, {
      method: 'POST'
    })
  )
}

/** `GET /sync-reviews/{id}`: the reviewer's own review. */
export async function getNodeReview(
  projectId: string,
  reviewId: string,
  client: ApiClient = api
): Promise<NodeReview> {
  return decodeNodeReview(await client.request<unknown>(reviewPath(projectId, reviewId)))
}

/** `POST /sync-reviews/{id}/apply`: commits the staged copy; no connector call. */
export async function applyNodeReview(
  projectId: string,
  reviewId: string,
  client: ApiClient = api
): Promise<{ job_id: string }> {
  return decodeApply(
    await client.request<unknown>(`${reviewPath(projectId, reviewId)}/apply`, { method: 'POST' })
  )
}
