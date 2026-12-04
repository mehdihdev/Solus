// The team's humanised activity feed on Home (SOLUSDEV-244 / HOME H5) —
// extracted from the retired Team screen: a six-item preview with actor attribution
// (SOLUSDEV-330: repeated syncs grouped per source), and the view-all dialog carrying the server
// total and cursor paging (docs/wireflows/activity-feed.md).
import { useState } from 'react'
import { Card } from '../../components/ui/Card'
import { Mono } from '../../components/ui/Mono'
import type { ActivityApi, TeamMemberApi } from '../../lib/api/resources'
import { TeamFeedRows } from '../team/ActivityFeedRows'
import { ActivityModal, ViewAllActivityButton } from '../team/ActivityModal'
import { ACTIVITY_PREVIEW_COUNT } from '../team/activityFeed.constants'

export interface TeamActivityPanelProps {
  activity: readonly ActivityApi[]
  members: readonly TeamMemberApi[]
  total: number
  hasMore: boolean
  onLoadMore: () => Promise<void>
}

export function TeamActivityPanel({
  activity,
  members,
  total,
  hasMore,
  onLoadMore
}: TeamActivityPanelProps): React.JSX.Element {
  const [showAll, setShowAll] = useState(false)
  return (
    <Card pad={0}>
      <div
        style={{
          padding: '13px 16px',
          borderBottom: '1px solid var(--bd)',
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center'
        }}
      >
        <Mono size={9.5}>TEAM ACTIVITY</Mono>
        <Mono size={9}>RECENT</Mono>
      </div>
      {activity.length === 0 && (
        <div style={{ padding: '18px 16px', fontSize: 12, color: 'var(--mut)' }}>
          No activity yet. Syncs, invites, and project changes will show up here.
        </div>
      )}
      <TeamFeedRows rows={activity} members={members} limit={ACTIVITY_PREVIEW_COUNT} padX={16} />
      {total > ACTIVITY_PREVIEW_COUNT && (
        <ViewAllActivityButton total={total} onClick={() => setShowAll(true)} />
      )}
      {showAll && (
        <ActivityModal
          activity={[...activity]}
          total={total}
          members={members}
          hasMore={hasMore}
          onLoadMore={onLoadMore}
          onClose={() => setShowAll(false)}
        />
      )}
    </Card>
  )
}
