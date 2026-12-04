// Shared rendering for grouped activity (SOLUSDEV-330, activity redesign): one row per feed
// item and the project feed's summary strip. A sync is attributed to its SOURCE (logo + name),
// never to "Someone"; payload text always renders as React text.
import { Avatar } from '../../components/ui/Avatar'
import { DomainChip } from '../../components/ui/DomainChip'
import { Mono } from '../../components/ui/Mono'
import { Spark } from '../../components/ui/Spark'
import type { ActivityApi, TeamMemberApi } from '../../lib/api/resources'
import { relativeTime } from '../../lib/relativeTime'
import { useMemo } from 'react'
import { dcol } from '../../theme/tokens.constants'
import { ProviderMark } from '../workspace/ConnectedAccountsCard'
import { LOCAL_FOLDER_MARK, LOCAL_SOURCE_TYPE } from '../workspace/connectedAccounts'
import { activityText, actorName } from './activityText'
import {
  buildFeedItems,
  deltaParts,
  domainId,
  sourceName,
  type DeltaTone,
  type FeedItem,
  type FeedSummary,
  type SourceLookup
} from './activityItems'

export interface FeedItemRowProps {
  item: FeedItem
  /** Roster for team events' actors; omit where none is loaded. */
  members?: readonly TeamMemberApi[]
  sources?: SourceLookup
  /** Narrow columns: no domain chip, no run sparkline. */
  compact?: boolean
  /** Horizontal padding, for lists that run edge to edge in their card. */
  padX?: number
}

const TONE: Readonly<Record<DeltaTone, string>> = {
  ok: 'var(--ok)',
  tx: 'var(--tx)',
  err: 'var(--err)',
  warn: 'var(--warn)'
}
/** Bars in an idle run's sparkline, and the fewest runs worth drawing one for. */
const SPARK_BINS = 12
const SPARK_MIN_RUNS = 3

type SyncLike = Exclude<FeedItem, { kind: 'event' }>

function newestRow(item: FeedItem): ActivityApi {
  return item.kind === 'event' ? item.row : item.rows[0]
}

function timeLabel(item: FeedItem): string {
  const newest = relativeTime(item.at)
  if (item.kind === 'event' || item.rows.length < 2) return newest
  const oldest = relativeTime(item.rows[item.rows.length - 1].created_at)
  return oldest === newest ? newest : `${oldest} – ${newest}`
}

/** Runs per time bin across the run's span, oldest bin first. */
function runBins(rows: readonly ActivityApi[]): number[] {
  const times = rows.map((r) => Date.parse(r.created_at)).filter((t) => !Number.isNaN(t))
  if (times.length === 0) return []
  let lo = times[0]
  let hi = times[0]
  for (const t of times) {
    lo = Math.min(lo, t)
    hi = Math.max(hi, t)
  }
  const span = hi - lo || 1
  const bins = new Array<number>(SPARK_BINS).fill(0)
  for (const t of times) {
    bins[Math.min(SPARK_BINS - 1, Math.floor(((t - lo) / span) * SPARK_BINS))] += 1
  }
  return bins
}

function SourceMark({
  item,
  sources
}: {
  item: SyncLike
  sources?: SourceLookup
}): React.JSX.Element {
  const known = item.sourceId ? sources?.[item.sourceId] : undefined
  if (known) {
    const mark =
      known.type === LOCAL_SOURCE_TYPE ? LOCAL_FOLDER_MARK : known.type.slice(0, 2).toUpperCase()
    return <ProviderMark entry={{ id: known.type, mark }} />
  }
  const d = domainId(newestRow(item).domain)
  return (
    <span aria-hidden style={{ ...TILE, color: d ? dcol(d) : 'var(--mut)' }}>
      {d ? d.toUpperCase() : '··'}
    </span>
  )
}

function syncVerb(item: SyncLike): { text: string; color: string } {
  const n = item.rows.length
  if (item.kind === 'failed')
    return { text: n > 1 ? `sync failed ×${n}` : 'sync failed', color: 'var(--warn)' }
  if (item.kind === 'sync')
    return {
      text: n > 1 ? `synced ${n} times · same change each run` : 'synced',
      color: 'var(--mut)'
    }
  return {
    text: n > 1 ? `synced ${n} times · nothing new` : 'synced · nothing new',
    color: 'var(--mut)'
  }
}

function SyncBody({
  item,
  sources,
  compact
}: FeedItemRowProps & { item: SyncLike }): React.JSX.Element {
  const row = newestRow(item)
  const d = domainId(row.domain)
  const verb = syncVerb(item)
  return (
    <>
      <div style={HEADLINE}>
        <strong style={{ fontWeight: 600 }}>
          {sourceName(item.sourceId, row.domain, sources)}
        </strong>
        <span style={{ color: verb.color }}>{verb.text}</span>
        {!compact && d && <DomainChip d={d} small />}
      </div>
      <SyncDetail item={item} compact={compact} />
    </>
  )
}

/** Under the headline: a change's counts, a failure's reason, an idle run's errors and pace. */
function SyncDetail({
  item,
  compact
}: {
  item: SyncLike
  compact?: boolean
}): React.JSX.Element | null {
  if (item.kind === 'sync')
    return (
      <div style={DELTAS}>
        {deltaParts(item.deltas).map((p) => (
          <span key={p.text} style={{ color: TONE[p.tone] }}>
            {p.text}
          </span>
        ))}
      </div>
    )
  if (item.kind === 'failed')
    return item.message ? <span style={DETAIL}>{item.message}</span> : null
  const n = item.erroredRuns
  return (
    <>
      {n > 0 && (
        <span style={{ ...DETAIL, color: 'var(--warn)' }}>
          {n === 1 ? '1 run reported item errors' : `${n} runs reported item errors`}
        </span>
      )}
      {!compact && item.rows.length >= SPARK_MIN_RUNS && (
        <Spark values={runBins(item.rows)} w={120} h={16} color="var(--mut)" />
      )}
    </>
  )
}

/** One grouped feed item: who or what acted, what happened, and when. */
export function FeedItemRow(props: FeedItemRowProps): React.JSX.Element {
  const { item, members } = props
  const actor = item.kind === 'event' && members ? actorName(item.row.actor_id, members) : null
  return (
    <div
      data-testid="feed-item"
      data-kind={item.kind}
      style={{ ...ROW, padding: `10px ${props.padX ?? 0}px` }}
    >
      {item.kind === 'event' ? (
        actor && <Avatar name={actor} size={26} />
      ) : (
        <SourceMark item={item} sources={props.sources} />
      )}
      <div style={BODY}>
        {item.kind === 'event' ? (
          <div style={{ fontSize: 12.5, lineHeight: 1.5 }}>
            {actor && <strong style={{ fontWeight: 600 }}>{actor}</strong>}{' '}
            <span>{activityText(item.row)}</span>
          </div>
        ) : (
          <SyncBody {...props} item={item} />
        )}
      </div>
      <span style={TIME}>{timeLabel(item)}</span>
    </div>
  )
}

/** A team feed (Home column, panel, dialog): rows grouped, compact, with actors. */
export function TeamFeedRows({
  rows,
  members,
  sources,
  limit,
  padX
}: {
  rows: readonly ActivityApi[]
  members?: readonly TeamMemberApi[]
  sources?: SourceLookup
  /** Show at most this many grouped items. */
  limit?: number
  padX?: number
}): React.JSX.Element {
  const items = useMemo(() => buildFeedItems(rows), [rows])
  return (
    <>
      {items.slice(0, limit).map((item) => (
        <FeedItemRow
          key={item.key}
          item={item}
          members={members}
          sources={sources}
          compact
          padX={padX}
        />
      ))}
    </>
  )
}

function Cell({
  label,
  value,
  sub,
  color
}: {
  label: string
  value: React.ReactNode
  sub?: string
  color?: string
}): React.JSX.Element {
  return (
    <div style={CELL}>
      <Mono size={9} color="var(--mut)">
        {label}
      </Mono>
      <span style={{ fontSize: 12.5, color: color ?? 'var(--tx)' }}>{value}</span>
      {sub && <span style={DETAIL}>{sub}</span>}
    </div>
  )
}

/** Last change, sync runs and failing sources — over the LOADED rows only (feed honesty). */
export function FeedSummaryStrip({
  summary,
  sources
}: {
  summary: FeedSummary
  sources?: SourceLookup
}): React.JSX.Element {
  const change = summary.lastChange
  const failing = summary.attention
  const first = failing[0]
  return (
    <div data-testid="feed-summary" style={STRIP}>
      {change ? (
        <Cell
          label="LAST CHANGE"
          value={
            <>
              {sourceName(change.sourceId, change.row.domain, sources)} ·{' '}
              <span style={{ color: TONE[deltaParts(change.deltas)[0].tone] }}>
                {deltaParts(change.deltas)[0].text}
              </span>
            </>
          }
          sub={relativeTime(change.at)}
        />
      ) : (
        <Cell label="LAST CHANGE" value="None in loaded events" color="var(--mut)" />
      )}
      <Cell
        label="SYNCS"
        value={`${summary.runs} sync runs`}
        sub={`${summary.idleRuns} found nothing new`}
      />
      <Cell
        label="NEEDS ATTENTION"
        value={
          failing.length > 0
            ? `${failing.length} failing source${failing.length === 1 ? '' : 's'}`
            : 'No failed syncs'
        }
        color={failing.length > 0 ? 'var(--warn)' : 'var(--ok)'}
        sub={
          first
            ? `${sourceName(first.sourceId, first.rows[0].domain, sources)}${first.message ? ` · ${first.message}` : ''}`
            : undefined
        }
      />
    </div>
  )
}

const ROW: React.CSSProperties = {
  display: 'flex',
  alignItems: 'flex-start',
  gap: 12,
  padding: '10px 0',
  borderTop: '1px solid var(--bd)'
}
const BODY: React.CSSProperties = {
  flex: 1,
  minWidth: 0,
  display: 'flex',
  flexDirection: 'column',
  gap: 4
}
const HEADLINE: React.CSSProperties = {
  display: 'flex',
  flexWrap: 'wrap',
  alignItems: 'center',
  columnGap: 8,
  rowGap: 2,
  fontSize: 12.5,
  lineHeight: 1.4
}
const DELTAS: React.CSSProperties = {
  display: 'flex',
  flexWrap: 'wrap',
  columnGap: 12,
  fontFamily: 'var(--font-mono)',
  fontSize: 11
}
const DETAIL: React.CSSProperties = {
  fontSize: 11.5,
  color: 'var(--mut)',
  overflowWrap: 'anywhere'
}
const TIME: React.CSSProperties = {
  fontSize: 11,
  color: 'var(--mut)',
  whiteSpace: 'nowrap',
  flexShrink: 0
}
const TILE: React.CSSProperties = {
  width: 28,
  height: 28,
  flexShrink: 0,
  borderRadius: 6,
  border: '1px solid var(--bd)',
  background: 'var(--sur2)',
  display: 'inline-flex',
  alignItems: 'center',
  justifyContent: 'center',
  fontFamily: 'var(--font-mono)',
  fontSize: 10,
  fontWeight: 600
}
const STRIP: React.CSSProperties = {
  display: 'flex',
  flexWrap: 'wrap',
  gap: 1,
  background: 'var(--bd)',
  border: '1px solid var(--bd)',
  borderRadius: 3,
  overflow: 'hidden',
  margin: '12px 0 4px'
}
const CELL: React.CSSProperties = {
  flex: '1 1 150px',
  minWidth: 0,
  background: 'var(--sur2)',
  padding: '9px 12px',
  display: 'flex',
  flexDirection: 'column',
  gap: 3
}
