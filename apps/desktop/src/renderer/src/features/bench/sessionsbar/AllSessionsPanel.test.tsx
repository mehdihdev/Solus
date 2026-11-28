import { fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { listRuns, type RunSummary } from '../runs/runsApi'
import { AllSessionsPanel } from './AllSessionsPanel'

vi.mock('../runs/runsApi', () => ({ listRuns: vi.fn() }))

const summary = (n: number, name: string): RunSummary => ({
  id: `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`,
  robot_id: null,
  session_id: null,
  name,
  origin: 'live',
  status: 'completed',
  started_at: new Date(2026, 10, 10 - n, 9, 0).toISOString(),
  ended_at: new Date(2026, 10, 10 - n, 9, 5).toISOString(),
  packet_count: 1,
  drop_count: 0,
  artifact_id: null
})

const first = [summary(1, 'one'), summary(2, 'two')]
const second = [summary(3, 'three')]

beforeEach(() => {
  vi.mocked(listRuns).mockReset()
})

const rowNames = (): string[] =>
  within(screen.getByRole('list'))
    .getAllByRole('button')
    .map((row) => row.textContent ?? '')

describe('AllSessionsPanel', () => {
  it('lists a page and Load more follows the cursor', async () => {
    vi.mocked(listRuns)
      .mockResolvedValueOnce({ runs: first, next_cursor: 'cursor-2' })
      .mockResolvedValueOnce({ runs: second, next_cursor: null })
    render(<AllSessionsPanel projectId="p" onOpenRun={vi.fn()} onClose={vi.fn()} />)
    expect(screen.getByRole('dialog', { name: 'All sessions' })).toBeInTheDocument()
    await screen.findByRole('button', { name: /one/ })
    expect(rowNames()).toHaveLength(2)
    expect(vi.mocked(listRuns).mock.calls[0].slice(0, 2)).toEqual(['p', undefined])
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }))
    await screen.findByRole('button', { name: /three/ })
    expect(vi.mocked(listRuns).mock.calls[1].slice(0, 2)).toEqual(['p', 'cursor-2'])
    expect(rowNames()).toHaveLength(3)
    expect(screen.queryByRole('button', { name: 'Load more' })).toBeNull()
  })

  it('says a failed read with Retry, keeps the rows, and retries the same page', async () => {
    vi.mocked(listRuns)
      .mockResolvedValueOnce({ runs: first, next_cursor: 'cursor-2' })
      .mockRejectedValueOnce(new Error('down'))
      .mockResolvedValueOnce({ runs: second, next_cursor: null })
    render(<AllSessionsPanel projectId="p" onOpenRun={vi.fn()} onClose={vi.fn()} />)
    await screen.findByRole('button', { name: /one/ })
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }))
    expect(await screen.findByText('Sessions could not be loaded.')).toBeInTheDocument()
    expect(rowNames()).toHaveLength(2)
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await screen.findByRole('button', { name: /three/ })
    expect(vi.mocked(listRuns).mock.calls[2].slice(0, 2)).toEqual(['p', 'cursor-2'])
    expect(screen.queryByText('Sessions could not be loaded.')).toBeNull()
  })

  it('says a failed first read with Retry', async () => {
    vi.mocked(listRuns)
      .mockRejectedValueOnce(new Error('down'))
      .mockResolvedValueOnce({ runs: first, next_cursor: null })
    render(<AllSessionsPanel projectId="p" onOpenRun={vi.fn()} onClose={vi.fn()} />)
    expect(await screen.findByText('Sessions could not be loaded.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await screen.findByRole('button', { name: /one/ })
  })
})

describe('AllSessionsPanel: reading again', () => {
  const panel = (refreshKey: string): React.JSX.Element => (
    <AllSessionsPanel projectId="p" refreshKey={refreshKey} onOpenRun={vi.fn()} onClose={vi.fn()} />
  )

  it('reads the first page again when refreshKey changes, and not otherwise', async () => {
    vi.mocked(listRuns)
      .mockResolvedValueOnce({ runs: [], next_cursor: null })
      .mockResolvedValueOnce({ runs: [summary(4, 'imported')], next_cursor: null })
    const { rerender } = render(panel('0:0'))
    expect(await screen.findByText('Sessions · 0 · Nothing recorded yet')).toBeInTheDocument()
    rerender(panel('0:0'))
    expect(listRuns).toHaveBeenCalledTimes(1)

    rerender(panel('0:1'))
    await screen.findByRole('button', { name: /imported/ })
    expect(listRuns).toHaveBeenCalledTimes(2)
    expect(vi.mocked(listRuns).mock.calls[1].slice(0, 2)).toEqual(['p', undefined])
    expect(screen.queryByText('Sessions · 0 · Nothing recorded yet')).toBeNull()
  })

  it('keeps the pages Load more showed when it reads again: the first page is laid over them', async () => {
    const fresh = summary(4, 'imported')
    const renamed = { ...first[1], name: 'two, renamed' }
    vi.mocked(listRuns)
      .mockResolvedValueOnce({ runs: first, next_cursor: 'cursor-2' })
      .mockResolvedValueOnce({ runs: second, next_cursor: null })
      .mockResolvedValueOnce({ runs: [fresh, first[0], renamed], next_cursor: 'cursor-2' })
    const { rerender } = render(panel('a'))
    await screen.findByRole('button', { name: /one/ })
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }))
    await screen.findByRole('button', { name: /three/ })

    rerender(panel('b'))
    await screen.findByRole('button', { name: /imported/ })
    expect(vi.mocked(listRuns).mock.calls[2].slice(0, 2)).toEqual(['p', undefined])
    expect(rowNames()).toHaveLength(4)
    expect(screen.getByRole('button', { name: /two, renamed/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /three/ })).toBeInTheDocument()
    // The deepest page read had no next page: Load more does not read page 2 again.
    expect(screen.queryByRole('button', { name: 'Load more' })).toBeNull()
  })

  it('keeps the next page of the deepest page read when it reads again', async () => {
    vi.mocked(listRuns)
      .mockResolvedValueOnce({ runs: first, next_cursor: 'cursor-2' })
      .mockResolvedValueOnce({ runs: second, next_cursor: 'cursor-3' })
      .mockResolvedValueOnce({ runs: first, next_cursor: 'cursor-2' })
      .mockResolvedValueOnce({ runs: [summary(5, 'five')], next_cursor: null })
    const { rerender } = render(panel('a'))
    await screen.findByRole('button', { name: /one/ })
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }))
    await screen.findByRole('button', { name: /three/ })

    rerender(panel('b'))
    await vi.waitFor(() => expect(listRuns).toHaveBeenCalledTimes(3))
    fireEvent.click(await screen.findByRole('button', { name: 'Load more' }))
    await screen.findByRole('button', { name: /five/ })
    expect(vi.mocked(listRuns).mock.calls[3].slice(0, 2)).toEqual(['p', 'cursor-3'])
    expect(rowNames()).toHaveLength(4)
  })

  it('keeps the rows on show while it reads again', async () => {
    let answer: (page: { runs: RunSummary[]; next_cursor: null }) => void = () => {}
    vi.mocked(listRuns)
      .mockResolvedValueOnce({ runs: first, next_cursor: null })
      .mockReturnValueOnce(new Promise((resolve) => (answer = resolve)))
    const { rerender } = render(panel('a'))
    await screen.findByRole('button', { name: /one/ })

    rerender(panel('b'))
    expect(rowNames()).toHaveLength(2)
    answer({ runs: [summary(4, 'imported'), ...first], next_cursor: null })
    await screen.findByRole('button', { name: /imported/ })
    expect(rowNames()).toHaveLength(3)
  })
})

describe('AllSessionsPanel: rows, the import form and Escape', () => {
  it('opens the run of a row', async () => {
    vi.mocked(listRuns).mockResolvedValueOnce({ runs: first, next_cursor: null })
    const onOpenRun = vi.fn()
    render(<AllSessionsPanel projectId="p" onOpenRun={onOpenRun} onClose={vi.fn()} />)
    fireEvent.click(await screen.findByRole('button', { name: /two/ }))
    expect(onOpenRun).toHaveBeenCalledWith(first[1])
  })

  it('renders whatever is passed as importForm under the list, and nothing when absent', async () => {
    vi.mocked(listRuns).mockResolvedValue({ runs: first, next_cursor: null })
    const { unmount } = render(
      <AllSessionsPanel
        projectId="p"
        onOpenRun={vi.fn()}
        onClose={vi.fn()}
        importForm={<form aria-label="Import form" />}
      />
    )
    await screen.findByRole('button', { name: /one/ })
    const form = screen.getByRole('form', { name: 'Import form' })
    expect(
      screen.getByRole('list').compareDocumentPosition(form) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy()
    unmount()
    render(<AllSessionsPanel projectId="p" onOpenRun={vi.fn()} onClose={vi.fn()} />)
    await screen.findByRole('button', { name: /one/ })
    expect(screen.queryByRole('form')).toBeNull()
  })

  it('calls onClose on Escape', async () => {
    vi.mocked(listRuns).mockResolvedValue({ runs: [], next_cursor: null })
    const onClose = vi.fn()
    render(<AllSessionsPanel projectId="p" onOpenRun={vi.fn()} onClose={onClose} />)
    const panel = screen.getByRole('dialog', { name: 'All sessions' })
    expect(panel).toHaveFocus()
    fireEvent.keyDown(panel, { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(1)
    expect(await screen.findByText('Sessions · 0 · Nothing recorded yet')).toBeInTheDocument()
  })
})
