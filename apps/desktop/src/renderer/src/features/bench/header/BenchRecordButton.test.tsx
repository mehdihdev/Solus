// SOLUSDEV-330 P2-18: the header's Record button (live-bench.md §3, §14): Record, the REC timer,
// and the described, still-focusable refusal when nothing can be recorded.
import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { BenchRecordButton } from './BenchRecordButton'

const T0 = Date.parse('2026-11-18T10:00:00Z')

beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(T0)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('BenchRecordButton', () => {
  it('reads Record and starts with onStart', () => {
    const onStart = vi.fn()
    const onStop = vi.fn()
    render(<BenchRecordButton startedAt={null} canRecord onStart={onStart} onStop={onStop} />)
    const button = screen.getByRole('button', { name: 'Record' })
    expect(button).toHaveAttribute('aria-pressed', 'false')
    expect(button).not.toHaveAttribute('aria-disabled')
    fireEvent.click(button)
    expect(onStart).toHaveBeenCalledTimes(1)
    expect(onStop).not.toHaveBeenCalled()
  })

  it('reads REC 00:42 after 42 s, as a pressed button with a timer inside, and stops on click', () => {
    const onStart = vi.fn()
    const onStop = vi.fn()
    render(
      <BenchRecordButton
        startedAt={new Date(T0).toISOString()}
        canRecord
        onStart={onStart}
        onStop={onStop}
      />
    )
    act(() => {
      vi.advanceTimersByTime(42_000)
    })
    const button = screen.getByRole('button', { name: 'REC 00:42' })
    expect(button).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('timer')).toHaveTextContent('REC 00:42')
    expect(button).toContainElement(screen.getByRole('timer'))
    fireEvent.click(button)
    expect(onStop).toHaveBeenCalledTimes(1)
    expect(onStart).not.toHaveBeenCalled()
  })

  it('reads REC 1:02:07 past an hour', () => {
    render(
      <BenchRecordButton
        startedAt={new Date(T0 - 3727_000).toISOString()}
        canRecord
        onStart={vi.fn()}
        onStop={vi.fn()}
      />
    )
    expect(screen.getByRole('timer')).toHaveTextContent('REC 1:02:07')
  })

  it('stays focusable, does nothing and is described by its helper line when nothing can be recorded', () => {
    const onStart = vi.fn()
    render(
      <BenchRecordButton startedAt={null} canRecord={false} onStart={onStart} onStop={vi.fn()} />
    )
    const button = screen.getByRole('button', { name: 'Record' })
    expect(button).toHaveAttribute('aria-disabled', 'true')
    expect(button).not.toBeDisabled()
    button.focus()
    expect(button).toHaveFocus()
    fireEvent.click(button)
    expect(onStart).not.toHaveBeenCalled()
    expect(button).toHaveAccessibleDescription(
      'Record needs a part on the bench streaming from this computer.'
    )
  })

  it('has no helper line while recording can start', () => {
    render(<BenchRecordButton startedAt={null} canRecord onStart={vi.fn()} onStop={vi.fn()} />)
    expect(screen.getByRole('button', { name: 'Record' })).not.toHaveAccessibleDescription()
  })
})

describe('BenchRecordButton, stalled', () => {
  // L1: every session holding the recording is dead: the run is not filed until Stop, so the
  // button still stops it; it counts nothing and says why.
  it('stops counting and keeps Stop while the recording is stalled', () => {
    const onStop = vi.fn()
    render(
      <BenchRecordButton
        startedAt={new Date(T0).toISOString()}
        stalled
        canRecord={false}
        onStart={vi.fn()}
        onStop={onStop}
      />
    )
    expect(screen.queryByRole('timer')).toBeNull()
    const button = screen.getByRole('button', { name: 'Stop' })
    expect(button).toHaveAttribute('aria-pressed', 'true')
    expect(button).toHaveAccessibleDescription('Recording stopped with its session. Stop files it.')
    fireEvent.click(button)
    expect(onStop).toHaveBeenCalledTimes(1)
  })
})
