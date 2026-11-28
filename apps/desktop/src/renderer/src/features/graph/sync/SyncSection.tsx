// The Sync section of a source-backed node (SOLUSDEV-330 P8-33, spec 1.22 and 1.24; docs/
// wireflows/workspace.md "Sync section"): the status, the change chip, the sync button and its
// job, the policy radio with its unit line, the cost box (a metered source only), the owner line,
// and Used by. It reads on open and again on `graph.changed` (`useSyncSection`), never polls, and
// draws nothing for a node with no section. Every name (the unit, the parts, the owner, the
// provider word) is ingested data and renders as React text only.
import type { CSSProperties } from 'react'
import { Button } from '../../../components/ui/Button'
import { CAD_NODE_COPY } from '../cadnode/cadNodeCopy.constants'
import { ReviewButton, ReviewPanel } from './ReviewPanel'
import type { SyncCost, SyncPolicy, SyncSectionData } from './syncApi'
import { SYNC_COPY } from './syncCopy.constants'
import { useNodeReview } from './useNodeReview'
import { useSyncSection, type SyncSectionState } from './useSyncSection'

export interface SyncSectionProps {
  projectId: string | null
  entityId: string
}

const MINUTE = 60_000
const HOUR = 60 * MINUTE
const DAY = 24 * HOUR
const POLICIES: readonly SyncPolicy[] = ['tell_me', 'automatic', 'nothing']
// The design's words for B2: the cost box on `--bg` with a `--bd` border and radius 4, the
// policy radio in the `--acc` accent (inline, so they hold over `.sync-sec .sync-cost`).
const COST_BOX_STYLE: CSSProperties = {
  background: 'var(--bg)',
  border: '1px solid var(--bd)',
  borderRadius: 4
}
const RADIO_STYLE: CSSProperties = { accentColor: 'var(--acc)' }

/** `4 min ago`, `1 h ago`, `3 days ago`. */
function agoWords(iso: string, now: number): string {
  const ms = Math.max(0, now - Date.parse(iso))
  const days = Math.floor(ms / DAY)
  if (days > 0) return `${days} ${days === 1 ? 'day' : 'days'} ago`
  if (ms >= HOUR) return `${Math.floor(ms / HOUR)} h ago`
  return `${Math.floor(ms / MINUTE)} min ago`
}

/** `automatic` spends calls: on a metered source only a person who may spend can choose it. */
const automaticLocked = (section: SyncSectionData): boolean =>
  section.cost !== null && !section.can_spend

function Status({
  section,
  now
}: {
  section: SyncSectionData
  now: number
}): React.JSX.Element | null {
  if (section.synced_at === null) return null
  const ago = agoWords(section.synced_at, now)
  const words = section.checked ? SYNC_COPY.checked(ago) : SYNC_COPY.synced(ago)
  return (
    <p className="sync-status">
      <span className="sync-dot" aria-hidden="true" />
      <span>{words + (section.commit === null ? '' : SYNC_COPY.commit(section.commit))}</span>
    </p>
  )
}

function ChangeChip({
  section,
  now
}: {
  section: SyncSectionData
  now: number
}): React.JSX.Element | null {
  const mark = section.source_changed
  if (mark === null) return null
  const chip = mark.parts > 0 ? SYNC_COPY.changed(mark.parts) : SYNC_COPY.changedNoParts
  const noticed = SYNC_COPY.noticed(agoWords(mark.at, now), SYNC_COPY.via[mark.via])
  return (
    <p className="sync-change">
      <span className="sync-chip sync-chip-changed">{chip}</span>
      <span className="sync-noticed">{noticed + (mark.verified ? '' : SYNC_COPY.notVerified)}</span>
    </p>
  )
}

function Actions({
  projectId,
  section,
  state
}: {
  projectId: string | null
  section: SyncSectionData
  state: SyncSectionState
}): React.JSX.Element {
  const whole = section.unit.scope === 'source'
  const review = useNodeReview(projectId, section)
  return (
    <div className="sync-actions">
      {whole && <p className="sync-line">{SYNC_COPY.wholeSource}</p>}
      <div className="sync-buttons">
        <Button
          kind="primary"
          size="sm"
          disabled={state.busy || state.job !== null}
          onClick={() => state.syncNode(whole ? 'source' : 'unit')}
        >
          {whole ? SYNC_COPY.syncSource : SYNC_COPY.syncNode}
        </Button>
        <ReviewButton review={review} />
        {/* The job's state is the server's word (`status`), data like a name. */}
        {state.job && <span className="sync-job">{state.job.status}</span>}
      </div>
      {state.refusal && (
        <p className="sync-refusal" role="alert">
          {state.refusal}
        </p>
      )}
      <ReviewPanel review={review} />
    </div>
  )
}

function PolicyChoice({
  section,
  policy,
  onChoose
}: {
  section: SyncSectionData
  policy: SyncPolicy
  onChoose: (policy: SyncPolicy) => void
}): React.JSX.Element {
  const chosen = section.sync_policy === policy
  return (
    <label className="sync-policy-row">
      <input
        type="radio"
        style={RADIO_STYLE}
        name={`sync-policy-${section.entity_id}`}
        checked={chosen}
        disabled={policy === 'automatic' && automaticLocked(section)}
        onChange={() => onChoose(policy)}
      />
      <span>{SYNC_COPY.policy[policy]}</span>
      {chosen && section.policy_default && (
        <span className="sync-default">{SYNC_COPY.isDefault}</span>
      )}
    </label>
  )
}

/** Whose calls these are, when a metered source is not the person's to spend: drawn only from
 *  the server's reason (A12); any other reason, or none, draws no line (a wrong line is worse). */
function ownerLine(section: SyncSectionData): string | null {
  if (!automaticLocked(section)) return null
  if (section.spend_refusal === 'older_connection') return SYNC_COPY.olderConnection
  const { owner_name: name, provider_label: provider } = section
  if (section.spend_refusal !== 'not_owner' || name === null || provider === null) return null
  return SYNC_COPY.owner(name, provider)
}

function Policy({
  section,
  onChoose
}: {
  section: SyncSectionData
  onChoose: (policy: SyncPolicy) => void
}): React.JSX.Element {
  const owner = ownerLine(section)
  return (
    <fieldset className="sync-policy">
      <legend>{SYNC_COPY.policyTitle}</legend>
      {POLICIES.map((policy) => (
        <PolicyChoice key={policy} section={section} policy={policy} onChoose={onChoose} />
      ))}
      <p className="sync-line">
        {section.unit.scope === 'document'
          ? SYNC_COPY.appliesTo(section.unit.label)
          : SYNC_COPY.appliesSource}
      </p>
      {owner && <p className="sync-owner">{owner}</p>}
    </fieldset>
  )
}

/** The cost box's lines after the estimate, in the wireflow's order. */
function costLines(cost: SyncCost): string[] {
  const used =
    cost.counted && cost.used !== null && cost.allowance !== null
      ? [SYNC_COPY.used(cost.used, cost.allowance)]
      : []
  const band =
    cost.band === 'degraded'
      ? [SYNC_COPY.degraded]
      : cost.band === 'exhausted'
        ? [SYNC_COPY.exhausted]
        : []
  return [
    ...used,
    cost.notices_free ? SYNC_COPY.noticesFree : SYNC_COPY.probes,
    ...(cost.counted ? [] : [SYNC_COPY.notCounted]),
    ...band
  ]
}

function CostBox({
  cost,
  provider
}: {
  cost: SyncCost
  provider: string | null
}): React.JSX.Element {
  return (
    <div className="sync-cost" style={COST_BOX_STYLE}>
      <p>{SYNC_COPY.cost(cost.estimate, provider)}</p>
      {costLines(cost).map((line) => (
        <p key={line}>{line}</p>
      ))}
    </div>
  )
}

function UsedBy({ usedBy }: { usedBy: SyncSectionData['used_by'] }): React.JSX.Element | null {
  if (!usedBy.twin && usedBy.parts.length === 0) return null
  return (
    <div className="sync-used-by">
      <h4>{SYNC_COPY.usedBy}</h4>
      <ul className="sync-chips">
        {usedBy.twin && <li className="sync-chip sync-chip-twin">{SYNC_COPY.twinChip}</li>}
        {usedBy.parts.map((part) => (
          <li key={part.id} className="sync-chip" data-link={part.link}>
            {part.name}
          </li>
        ))}
      </ul>
      {usedBy.more > 0 && <p className="sync-line">{CAD_NODE_COPY.insideMore(usedBy.more)}</p>}
      <p className="sync-line">{SYNC_COPY.usedByLine}</p>
    </div>
  )
}

export function SyncSection({ projectId, entityId }: SyncSectionProps): React.JSX.Element | null {
  const state = useSyncSection(projectId, entityId)
  const { section } = state
  if (section === null) return null
  // The clock of the read: `… ago` counts from when the section was read, not from each render.
  const now = state.readAt
  return (
    <section className="sync-sec" aria-label="Sync" data-current={state.current}>
      {!state.current && <p className="sync-line sync-not-current">{SYNC_COPY.notCurrent}</p>}
      <Status section={section} now={now} />
      <ChangeChip section={section} now={now} />
      {/* Keyed by the node: a review never carries over to another node's panel. */}
      <Actions key={section.entity_id} projectId={projectId} section={section} state={state} />
      <Policy section={section} onChoose={state.setPolicy} />
      {section.cost && <CostBox cost={section.cost} provider={section.provider_label} />}
      <UsedBy usedBy={section.used_by} />
    </section>
  )
}
