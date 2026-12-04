// One project's activity, inline on Home's project page (SOLUSDEV-317; grouped by SOLUSDEV-330):
// server-filtered rows grouped into feed items, the project's own total, paging, honest states.
import { fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { ActivityApi } from '../../lib/api/resources'
import { ProjectActivityFeed } from './ProjectActivityFeed'
import { useProjectActivity, type ProjectActivityData } from './useProjectActivity'

vi.mock('./useProjectActivity', () => ({ useProjectActivity: vi.fn() }))

const SOURCES = { 's-os': { name: 'Rover chassis', type: 'onshape' } }
const at = new Date(Date.now() - 3_600_000).toISOString()
let seq = 0
function row(type: string, payload: Record<string, unknown>, domain = 'mechanical'): ActivityApi {
  seq += 1
  return { id: `r${seq}`, type, domain, actor_id: null, project_id: 'p1', payload, created_at: at }
}

function feed(over: Partial<ProjectActivityData> = {}): void {
  vi.mocked(useProjectActivity).mockReturnValue({
    status: 'ready',
    activity: [],
    total: 0,
    hasMore: false,
    loadMore: vi.fn(async () => undefined),
    ...over
  })
}

const ROWS = [
  row('sync.completed', { source_id: 'lf' }, 'code'),
  row('sync.completed', { source_id: 'lf' }, 'code'),
  row('sync.completed', { source_id: 'lf' }, 'code'),
  row('sync.completed', { source_id: 's-os', entities_created: 38 }),
  row('project.created', { name: 'lerobot' }, '')
]

beforeEach(() => feed())

describe('ProjectActivityFeed', () => {
  it('groups no-change syncs and names sources instead of raw types', () => {
    feed({ activity: ROWS, total: 672 })
    render(<ProjectActivityFeed project={{ id: 'p1', teamId: 't1' }} sources={SOURCES} />)
    expect(screen.getByText('672 EVENTS')).toBeInTheDocument()
    expect(screen.getAllByTestId('feed-item')).toHaveLength(3)
    expect(screen.getByText('synced 3 times · nothing new')).toBeInTheDocument()
    expect(screen.getAllByText('Rover chassis').length).toBeGreaterThan(0)
    expect(screen.queryByText('sync: completed')).toBeNull()
    expect(screen.getByTestId('feed-summary')).toBeInTheDocument()
    expect(screen.getByText(/Showing 5 of 672/)).toBeInTheDocument()
  })

  it('filters by kind and says so when nothing matches', () => {
    feed({ activity: ROWS, total: 5 })
    render(<ProjectActivityFeed project={{ id: 'p1', teamId: 't1' }} sources={SOURCES} />)
    fireEvent.click(screen.getByRole('radio', { name: 'Team' }))
    expect(screen.getAllByTestId('feed-item')).toHaveLength(1)
    fireEvent.click(screen.getByRole('radio', { name: 'Changes' }))
    expect(screen.getAllByTestId('feed-item')).toHaveLength(1)
    feed({ activity: [ROWS[4]], total: 1 })
    fireEvent.click(screen.getByRole('radio', { name: 'Syncs' }))
    expect(
      screen.getByText('Nothing matches this filter in the loaded events.')
    ).toBeInTheDocument()
  })

  it("asks the server for this project's rows and renders payloads as text", () => {
    feed({ activity: [row('project.created', { name: '<b>Rover</b>' }, '')], total: 1 })
    const { container } = render(
      <ProjectActivityFeed project={{ id: 'p1', teamId: 't1' }} sources={SOURCES} />
    )
    expect(useProjectActivity).toHaveBeenCalledWith('t1', 'p1')
    expect(screen.getByText('1 EVENT')).toBeInTheDocument()
    expect(screen.getByText(/created the project/)).toBeInTheDocument()
    expect(container.querySelector('b')).toBeNull()
  })

  it('pages with Load more', () => {
    const loadMore = vi.fn(async () => undefined)
    feed({ activity: ROWS, total: 60, hasMore: true, loadMore })
    render(<ProjectActivityFeed project={{ id: 'p1', teamId: 't1' }} sources={SOURCES} />)
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }))
    expect(loadMore).toHaveBeenCalledOnce()
  })

  it('keeps its honest loading, offline and empty states', () => {
    feed({ status: 'loading' })
    const { rerender } = render(
      <ProjectActivityFeed project={{ id: 'p1', teamId: 't1' }} sources={SOURCES} />
    )
    expect(screen.getByText('Loading activity…')).toBeInTheDocument()
    feed({ status: 'offline' })
    rerender(<ProjectActivityFeed project={{ id: 'p1', teamId: 't1' }} sources={SOURCES} />)
    expect(screen.getByText(/Couldn.t load this project.s activity/)).toBeInTheDocument()
    feed()
    rerender(<ProjectActivityFeed project={{ id: 'p1', teamId: 't1' }} sources={SOURCES} />)
    expect(screen.getByText('No activity yet.')).toBeInTheDocument()
    expect(screen.queryByTestId('feed-summary')).toBeNull()
  })
})
