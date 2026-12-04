// One project's activity, in full, inline on Home's project page (SOLUSDEV-317; replaces the
// per-project dialog of SOLUSDEV-242). Server-filtered (`?project_id=`, API.md §2.2) so the
// total is the project's own and paging walks only its rows; a failed page keeps what is loaded
// (activity-feed.md). SOLUSDEV-330: rows are grouped into feed items — one line per run of
// no-change syncs, counts for syncs that moved the graph, failures with their reason — under
// day headers, with a filter and a summary of the LOADED rows.
import { useMemo, useState } from 'react'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { Mono } from '../../components/ui/Mono'
import { Segmented } from '../../components/ui/Segmented'
import { FeedItemRow, FeedSummaryStrip } from '../team/ActivityFeedRows'
import {
  FEED_FILTERS,
  buildFeedItems,
  feedSummary,
  filterItems,
  groupByDay,
  type FeedFilter,
  type FeedItem,
  type SourceLookup
} from '../team/activityItems'
import { useProjectActivity, type ProjectActivityData } from './useProjectActivity'

const NO_SOURCES: SourceLookup = {}

export interface ProjectActivityFeedProps {
  project: { id: string; teamId: string }
  /** The narrow side column: no domain chips or sparklines. */
  compact?: boolean
  /** Names this project's sources; Home reads them once and passes them down. */
  sources?: SourceLookup
}

export function ProjectActivityFeed({
  project,
  compact = false,
  sources = NO_SOURCES
}: ProjectActivityFeedProps): React.JSX.Element {
  const feed = useProjectActivity(project.teamId, project.id)
  const [filter, setFilter] = useState<FeedFilter>('All')
  const items = useMemo(() => buildFeedItems(feed.activity), [feed.activity])
  const summary = useMemo(() => feedSummary(items), [items])
  const shown = useMemo(() => filterItems(items, filter), [items, filter])
  const ready = feed.status === 'ready' && items.length > 0
  return (
    <Card pad={16}>
      <div style={HEADER}>
        <Mono size={9.5} color="var(--mut)" style={{ letterSpacing: '0.08em' }}>
          PROJECT ACTIVITY
        </Mono>
        {feed.status === 'ready' && (
          <Mono size={9} color="var(--mut)">
            {feed.total} {feed.total === 1 ? 'EVENT' : 'EVENTS'}
          </Mono>
        )}
        <div style={{ flex: 1 }} />
        {ready && (
          <Segmented
            options={FEED_FILTERS}
            value={filter}
            onChange={setFilter}
            size="sm"
            ariaLabel="Filter activity"
          />
        )}
      </div>
      {ready && <FeedSummaryStrip summary={summary} sources={sources} />}
      <FeedBody
        status={feed.status}
        items={shown}
        hasRows={items.length > 0}
        lookup={sources}
        compact={compact}
      />
      {ready && <FeedFooter feed={feed} />}
    </Card>
  )
}

/** Paging plus an honest count of what is loaded and that runs are grouped. */
function FeedFooter({ feed }: { feed: ProjectActivityData }): React.JSX.Element {
  const [loadingMore, setLoadingMore] = useState(false)
  const loadMore = async (): Promise<void> => {
    if (loadingMore) return
    setLoadingMore(true)
    try {
      await feed.loadMore()
    } finally {
      setLoadingMore(false)
    }
  }
  return (
    <div style={FOOTER}>
      {feed.hasMore && (
        <Button kind="ghost" size="sm" disabled={loadingMore} onClick={() => void loadMore()}>
          {loadingMore ? 'Loading…' : 'Load more'}
        </Button>
      )}
      <span style={{ fontSize: 11, color: 'var(--mut)' }}>
        Showing {feed.activity.length} of {feed.total} · repeated syncs with no changes are grouped
      </span>
    </div>
  )
}

function FeedBody({
  status,
  items,
  hasRows,
  lookup,
  compact
}: {
  status: ReturnType<typeof useProjectActivity>['status']
  items: FeedItem[]
  hasRows: boolean
  lookup: SourceLookup
  compact: boolean
}): React.JSX.Element {
  if (status === 'loading') return <Note>Loading activity…</Note>
  if (status === 'offline')
    return <Note>Couldn&apos;t load this project&apos;s activity. Try again in a moment.</Note>
  if (!hasRows) return <Note>No activity yet.</Note>
  if (items.length === 0) return <Note>Nothing matches this filter in the loaded events.</Note>
  return (
    <>
      {groupByDay(items).map((day) => (
        <section key={day.items[0].key} aria-label={day.label} style={{ marginTop: 14 }}>
          <div style={DAY}>
            <Mono size={9} color="var(--mut)" style={{ letterSpacing: '0.08em' }}>
              {day.label}
            </Mono>
            <div style={{ flex: 1, height: 1, background: 'var(--bd)' }} />
          </div>
          {day.items.map((item) => (
            <FeedItemRow key={item.key} item={item} sources={lookup} compact={compact} />
          ))}
        </section>
      ))}
    </>
  )
}

function Note({ children }: { children: React.ReactNode }): React.JSX.Element {
  return <div style={{ fontSize: 12, color: 'var(--mut)', padding: '6px 0' }}>{children}</div>
}

const HEADER: React.CSSProperties = {
  display: 'flex',
  flexWrap: 'wrap',
  alignItems: 'center',
  gap: 10,
  marginBottom: 4
}
const DAY: React.CSSProperties = {
  display: 'flex',
  alignItems: 'center',
  gap: 10,
  paddingBottom: 6
}
const FOOTER: React.CSSProperties = {
  display: 'flex',
  flexWrap: 'wrap',
  alignItems: 'center',
  gap: 12,
  paddingTop: 12,
  marginTop: 4,
  borderTop: '1px solid var(--bd)'
}
