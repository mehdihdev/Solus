import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { listRuns, type RunSummary } from '../runs/runsApi'
import { BenchSessionsBar } from './BenchSessionsBar'

vi.mock('../runs/runsApi', () => ({ listRuns: vi.fn() }))

const at = (day: number, hour: number, minute: number, second = 0): string =>
  new Date(2026, 10, day, hour, minute, second).toISOString()

const summary = (over: Partial<RunSummary>): RunSummary => ({
  id: '00000000-0000-4000-8000-000000000001',
  robot_id: null,
  session_id: null,
  name: 'Baseline',
  origin: 'live',
  status: 'completed',
  started_at: at(18, 14, 0),
  ended_at: at(18, 14, 2),
  packet_count: 10,
  drop_count: 0,
  artifact_id: null,
  ...over
})

beforeEach(() => {
  vi.mocked(listRuns).mockReset()
  vi.mocked(listRuns).mockResolvedValue({ runs: [], next_cursor: null })
})
afterEach(() => {
  vi.useRealTimers()
})

describe('BenchSessionsBar', () => {
  it('is a nav named Sessions that says when nothing is recorded', async () => {
    render(<BenchSessionsBar projectId="p" onOpenRun={vi.fn()} />)
    const nav = screen.getByRole('navigation', { name: 'Sessions' })
    expect(await screen.findByText('Sessions · 0 · Nothing recorded yet')).toBeInTheDocument()
    expect(nav).toContainElement(screen.getByRole('button', { name: 'All sessions' }))
    expect(listRuns).toHaveBeenCalledTimes(1)
    expect(vi.mocked(listRuns).mock.calls[0][0]).toBe('p')
  })

  it('opens a run when its chip is clicked, and renders names as text', async () => {
    // The day the run was recorded: the chip reads "today" whatever day the test runs.
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date(2026, 10, 18, 15, 0, 0))
    const run = summary({ name: '<b>pick</b>' })
    vi.mocked(listRuns).mockResolvedValue({ runs: [run], next_cursor: 'next' })
    const onOpenRun = vi.fn()
    const { container } = render(<BenchSessionsBar projectId="p" onOpenRun={onOpenRun} />)
    const chip = await screen.findByRole('button', { name: '<b>pick</b> · 2 min · today' })
    expect(screen.getByText('Sessions · 1+')).toBeInTheDocument()
    expect(container.querySelector('b')).toBeNull()
    fireEvent.click(chip)
    expect(onOpenRun).toHaveBeenCalledWith(run)
  })

  it('marks an imported chip and a running chip', async () => {
    vi.mocked(listRuns).mockResolvedValue({
      runs: [
        summary({ id: '00000000-0000-4000-8000-000000000002', name: 'a.json', origin: 'recorded' }),
        summary({ status: 'running', ended_at: null, started_at: new Date().toISOString() })
      ],
      next_cursor: null
    })
    render(<BenchSessionsBar projectId="p" onOpenRun={vi.fn()} />)
    const imported = await screen.findByRole('button', { name: /a\.json · opened/ })
    expect(imported).toHaveAttribute('data-tone', 'imported')
    expect(screen.getByRole('button', { name: /^Recording now/ })).toHaveAttribute(
      'data-tone',
      'recording'
    )
  })

  it('draws a pending chip (a recording file uploading) before the run chips (P6)', async () => {
    vi.mocked(listRuns).mockResolvedValue({ runs: [summary({})], next_cursor: null })
    render(
      <BenchSessionsBar
        projectId="p"
        onOpenRun={vi.fn()}
        pendingChip={<span data-testid="pending">arm.db3 · uploading 42%</span>}
      />
    )
    await screen.findByText('Sessions · 1')
    const chips = screen.getByTestId('pending').parentElement
    expect(chips).toHaveClass('bench-sessions-bar__chips')
    expect(chips?.firstElementChild).toBe(screen.getByTestId('pending'))
    expect(chips?.children).toHaveLength(2)
  })

  it('advances the running chip timer', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date(2026, 10, 18, 15, 0, 0))
    vi.mocked(listRuns).mockResolvedValue({
      runs: [summary({ status: 'running', ended_at: null, started_at: at(18, 14, 59, 18) })],
      next_cursor: null
    })
    render(<BenchSessionsBar projectId="p" onOpenRun={vi.fn()} />)
    await act(async () => {
      await Promise.resolve()
    })
    expect(screen.getByRole('button', { name: 'Recording now · 00:42' })).toBeInTheDocument()
    act(() => {
      vi.advanceTimersByTime(3000)
    })
    expect(screen.getByRole('button', { name: 'Recording now · 00:45' })).toBeInTheDocument()
  })
})

describe('BenchSessionsBar: reads and the panel', () => {
  it('reads the first page again when refreshKey changes, and not otherwise', async () => {
    const onOpenRun = vi.fn()
    const { rerender } = render(
      <BenchSessionsBar projectId="p" refreshKey={1} onOpenRun={onOpenRun} />
    )
    await screen.findByText('Sessions · 0 · Nothing recorded yet')
    rerender(<BenchSessionsBar projectId="p" refreshKey={1} onOpenRun={onOpenRun} />)
    expect(listRuns).toHaveBeenCalledTimes(1)
    vi.mocked(listRuns).mockResolvedValue({ runs: [summary({})], next_cursor: null })
    rerender(<BenchSessionsBar projectId="p" refreshKey={2} onOpenRun={onOpenRun} />)
    expect(await screen.findByText('Sessions · 1')).toBeInTheDocument()
    expect(listRuns).toHaveBeenCalledTimes(2)
    expect(vi.mocked(listRuns).mock.calls[1][1]).toBeUndefined()
  })

  it('says a failed read and retries, never claiming nothing was recorded', async () => {
    vi.mocked(listRuns).mockRejectedValueOnce(new Error('down'))
    render(<BenchSessionsBar projectId="p" onOpenRun={vi.fn()} />)
    expect(await screen.findByText('Sessions could not be loaded.')).toBeInTheDocument()
    expect(screen.queryByText('Sessions · 0 · Nothing recorded yet')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('Sessions · 0 · Nothing recorded yet')).toBeInTheDocument()
  })

  it('opens All sessions, and Escape closes it and returns focus', async () => {
    render(<BenchSessionsBar projectId="p" onOpenRun={vi.fn()} importForm={<p>the form</p>} />)
    const opener = screen.getByRole('button', { name: 'All sessions' })
    expect(opener).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(opener)
    const panel = await screen.findByRole('dialog', { name: 'All sessions' })
    expect(opener).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText('the form')).toBeInTheDocument()
    fireEvent.keyDown(panel, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(opener).toHaveFocus()
  })

  it('reads the open All sessions list again too when refreshKey changes', async () => {
    const onOpenRun = vi.fn()
    const { rerender } = render(
      <BenchSessionsBar projectId="p" refreshKey="0:0" onOpenRun={onOpenRun} />
    )
    fireEvent.click(screen.getByRole('button', { name: 'All sessions' }))
    const panel = await screen.findByRole('dialog', { name: 'All sessions' })
    await waitFor(() => expect(listRuns).toHaveBeenCalledTimes(2))
    expect(panel.querySelector('li button')).toBeNull()

    // An import from the panel's own form: the new session shows in the list it is under.
    vi.mocked(listRuns).mockResolvedValue({
      runs: [summary({ name: 'a.json', origin: 'recorded' })],
      next_cursor: null
    })
    rerender(<BenchSessionsBar projectId="p" refreshKey="0:1" onOpenRun={onOpenRun} />)
    await waitFor(() => expect(panel.querySelector('li button')).toHaveTextContent(/a\.json/))
    expect(screen.getByRole('dialog', { name: 'All sessions' })).toBe(panel)
  })

  it('closes the panel when a run is opened from it', async () => {
    const run = summary({ name: 'Old one' })
    vi.mocked(listRuns).mockResolvedValue({ runs: [run], next_cursor: null })
    const onOpenRun = vi.fn()
    render(<BenchSessionsBar projectId="p" onOpenRun={onOpenRun} />)
    fireEvent.click(screen.getByRole('button', { name: 'All sessions' }))
    const panel = await screen.findByRole('dialog', { name: 'All sessions' })
    const row = await waitFor(() => {
      const found = panel.querySelector('li button')
      if (!found) throw new Error('no row yet')
      return found
    })
    fireEvent.click(row)
    expect(onOpenRun).toHaveBeenCalledWith(run)
    expect(screen.queryByRole('dialog')).toBeNull()
  })
})
