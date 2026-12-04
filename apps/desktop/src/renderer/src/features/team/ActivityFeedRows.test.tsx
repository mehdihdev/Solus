import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { ActivityApi, TeamMemberApi } from '../../lib/api/resources'
import { FeedItemRow, FeedSummaryStrip } from './ActivityFeedRows'
import { buildFeedItems, feedSummary } from './activityItems'

const MEMBERS: TeamMemberApi[] = [
  { user_id: 'u1', email: 'maya@strider.dev', name: 'Maya Krishnan', role: 'owner', joined_at: '' }
]
let seq = 0
function row(type: string, payload: Record<string, unknown>, over: Partial<ActivityApi> = {}) {
  seq += 1
  return {
    id: `r${seq}`,
    type,
    domain: 'mechanical',
    actor_id: null,
    project_id: 'p1',
    payload,
    created_at: new Date(Date.now() - 3_600_000).toISOString(),
    ...over
  } satisfies ActivityApi
}
const SOURCES = { s1: { name: 'Rover chassis', type: 'onshape' } }

function renderItem(rows: ActivityApi[], members?: TeamMemberApi[]) {
  const [item] = buildFeedItems(rows)
  return render(<FeedItemRow item={item} members={members} sources={SOURCES} />)
}

describe('FeedItemRow', () => {
  it('shows an idle run once, by source name and run count, never as "Someone"', () => {
    renderItem([
      row('sync.completed', { source_id: 's1' }),
      row('sync.completed', { source_id: 's1' }),
      row('sync.completed', { source_id: 's1' })
    ])
    expect(screen.getByText('Rover chassis')).toBeInTheDocument()
    expect(screen.getByText('synced 3 times · nothing new')).toBeInTheDocument()
    expect(screen.queryByText(/Someone/)).toBeNull()
  })

  it('notes item errors on an idle run, and shows one time when both ends match', () => {
    renderItem([
      row('sync.completed', { source_id: 's1', errors: 1 }),
      row('sync.completed', { source_id: 's1', errors: 1 })
    ])
    expect(screen.getByText('synced 2 times · nothing new')).toBeInTheDocument()
    expect(screen.getByText('2 runs reported item errors')).toBeInTheDocument()
    expect(screen.getByText('1h ago')).toBeInTheDocument()
  })

  it('shows what a changing sync moved', () => {
    renderItem([
      row('sync.completed', { source_id: 's1', entities_created: 38, entities_updated: 12 })
    ])
    expect(screen.getByText('synced')).toBeInTheDocument()
    expect(screen.getByText('+38 entities')).toBeInTheDocument()
    expect(screen.getByText('12 updated')).toBeInTheDocument()
  })

  it('says how many times an identical change repeated', () => {
    renderItem([
      row('sync.completed', { source_id: 's1', entities_updated: 2 }),
      row('sync.completed', { source_id: 's1', entities_updated: 2 })
    ])
    expect(screen.getByText('synced 2 times · same change each run')).toBeInTheDocument()
    expect(screen.getByText('2 updated')).toBeInTheDocument()
  })

  it('shows a failure with its message and how many times it repeated', () => {
    renderItem([
      row('sync.failed', {
        source_id: 's1',
        code: 'rate_limited',
        message: 'Onshape asked us to wait'
      }),
      row('sync.failed', {
        source_id: 's1',
        code: 'rate_limited',
        message: 'Onshape asked us to wait'
      })
    ])
    expect(screen.getByText('sync failed ×2')).toBeInTheDocument()
    expect(screen.getByText('Onshape asked us to wait')).toBeInTheDocument()
  })

  it('names an unknown source by its domain', () => {
    renderItem([row('sync.completed', { source_id: 'gone', entities_created: 1 })])
    expect(screen.getByText('CAD source')).toBeInTheDocument()
  })

  it('shows a team event with its actor when a roster is given', () => {
    renderItem(
      [row('project.created', { name: 'Rover' }, { actor_id: 'u1', domain: null })],
      MEMBERS
    )
    expect(screen.getByText('Maya Krishnan')).toBeInTheDocument()
    expect(screen.getByText('created the project "Rover"')).toBeInTheDocument()
  })

  it('renders payload text as text, never markup', () => {
    const { container } = renderItem([
      row('sync.failed', { source_id: 's1', code: 'x', message: '<img src=x onerror=alert(1)>' })
    ])
    expect(container.querySelector('img[src="x"]')).toBeNull()
    expect(screen.getByText('<img src=x onerror=alert(1)>')).toBeInTheDocument()
  })
})

describe('FeedSummaryStrip', () => {
  it('summarises the loaded window', () => {
    const items = buildFeedItems([
      row('sync.failed', { source_id: 's1', code: 'rate_limited', message: 'wait' }),
      row('sync.completed', { source_id: 'lf' }, { domain: 'code' }),
      row('sync.completed', { source_id: 's1', entities_created: 4 })
    ])
    render(<FeedSummaryStrip summary={feedSummary(items)} sources={SOURCES} />)
    expect(screen.getByText('+4 entities')).toBeInTheDocument()
    expect(screen.getByText('3 sync runs')).toBeInTheDocument()
    expect(screen.getByText('1 found nothing new')).toBeInTheDocument()
    expect(screen.getByText('1 failing source')).toBeInTheDocument()
  })

  it('says so when nothing changed or failed in the loaded rows', () => {
    const items = buildFeedItems([row('sync.completed', { source_id: 'lf' }, { domain: 'code' })])
    render(<FeedSummaryStrip summary={feedSummary(items)} sources={SOURCES} />)
    expect(screen.getByText('None in loaded events')).toBeInTheDocument()
    expect(screen.getByText('No failed syncs')).toBeInTheDocument()
  })
})
