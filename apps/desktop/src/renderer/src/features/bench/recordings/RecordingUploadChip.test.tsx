// SOLUSDEV-330 P6-22: the sessions bar's pending chip of a recording file (live-bench.md §11,
// §15): its words by phase, the stale mark of decision 35, a failure's line with Retry, Cancel.
import { fireEvent, render, screen, type RenderResult } from '@testing-library/react'
import { describe, expect, it, vi, type Mock } from 'vitest'
import { BENCH_COPY } from '../benchCopy.constants'
import { RecordingUploadChip } from './RecordingUploadChip'
import type { RecordingChip } from './useRecordingImport'

const COPY = BENCH_COPY.recording.chip

interface ChipRig extends RenderResult {
  onCancel: Mock
  onRetry: Mock
}

function draw(chip: RecordingChip): ChipRig {
  const onCancel = vi.fn()
  const onRetry = vi.fn()
  const view = render(<RecordingUploadChip chip={chip} onCancel={onCancel} onRetry={onRetry} />)
  return { ...view, onCancel, onRetry }
}

describe('RecordingUploadChip', () => {
  it('shows the upload with its percentage, and Cancel cancels', () => {
    const { container, onCancel } = draw({ phase: 'uploading', name: 'arm.db3', pct: 42 })
    expect(screen.getByText('arm.db3 · uploading 42%')).toBeInTheDocument()
    expect(container.firstElementChild).toHaveAttribute('data-phase', 'uploading')
    fireEvent.click(screen.getByRole('button', { name: COPY.cancel }))
    expect(onCancel).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('button', { name: COPY.retry })).toBeNull()
  })

  it('reads topics, then checks, each with Cancel', () => {
    const { rerender } = draw({ phase: 'reading', name: 'arm.db3', staleMs: null })
    expect(screen.getByText(COPY.reading('arm.db3'))).toBeInTheDocument()
    expect(screen.getByRole('button', { name: COPY.cancel })).toBeInTheDocument()
    rerender(
      <RecordingUploadChip
        chip={{ phase: 'checking', name: 'arm.db3', staleMs: null }}
        onCancel={vi.fn()}
        onRetry={vi.fn()}
      />
    )
    expect(screen.getByText('arm.db3 · checking')).toBeInTheDocument()
    expect(screen.queryByText(/last update/)).toBeNull()
  })

  it('keeps its words through a failed read, marked stale (decision 35)', () => {
    draw({ phase: 'checking', name: 'arm.db3', staleMs: 12_000 })
    expect(screen.getByText(COPY.judging('arm.db3'))).toBeInTheDocument()
    expect(screen.getByText(BENCH_COPY.header.stale(12_000))).toBeInTheDocument()
  })

  it("shows a failure's fixed line as an alert, with Retry", () => {
    const { onRetry, onCancel } = draw({ phase: 'failed', name: 'arm.db3', reason: 'unreadable' })
    expect(screen.getByRole('alert')).toHaveTextContent(BENCH_COPY.recording.failed.unreadable)
    fireEvent.click(screen.getByRole('button', { name: COPY.retry }))
    expect(onRetry).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: COPY.cancel }))
    expect(onCancel).toHaveBeenCalledTimes(1)
  })

  it('renders a name as text, never as markup', () => {
    const { container } = draw({
      phase: 'uploading',
      name: '<img src=x onerror=alert(1)>.mcap',
      pct: 5
    })
    expect(screen.getByText('<img src=x onerror=alert(1)>.mcap · uploading 5%')).toBeInTheDocument()
    expect(container.querySelector('img')).toBeNull()
  })
})
