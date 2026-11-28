// SOLUSDEV-330 P2 fixes (DA2): the refusal in the header's one message slot (live-bench.md §3,
// §15). It is the answer to the person's last act: their next act on the bench clears it, and a
// line that arrives after it (a failed part read, a blocked stream) is not hidden behind it.
import { act, renderHook, type RenderHookResult } from '@testing-library/react'
import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { useBenchRefusals, type BenchRefusals, type StandingLines } from './useBenchRefusals'

const QUIET: StandingLines = { failed: false, blocked: false }

interface ThreeSources {
  refuse: (index: number, text: string) => void
  refusals: BenchRefusals
}

/** Three action hooks' worth of `error` and `dismissError`, as the screen has them. */
function useThreeSources(lines: StandingLines): ThreeSources {
  const [errors, setErrors] = useState<(string | null)[]>([null, null, null])
  const refuse = (index: number, text: string): void =>
    setErrors((was) => was.map((error, at) => (at === index ? text : error)))
  const sources = errors.map((error, index) => ({
    error,
    dismissError: () => setErrors((was) => was.map((kept, at) => (at === index ? null : kept)))
  }))
  return { refuse, refusals: useBenchRefusals(sources, lines) }
}

const mount = (lines: StandingLines = QUIET): RenderHookResult<ThreeSources, StandingLines> =>
  renderHook((given: StandingLines) => useThreeSources(given), { initialProps: lines })

describe('useBenchRefusals', () => {
  it('shows no refusal when no action was refused', () => {
    expect(mount().result.current.refusals.text).toBeNull()
  })

  it('shows the refusal of whichever action was refused', () => {
    const { result } = mount()
    act(() => result.current.refuse(2, 'Nothing to record.'))
    expect(result.current.refusals.text).toBe('Nothing to record.')
  })

  it('clears every refusal at the person’s next act, before the act runs', () => {
    const { result } = mount()
    act(() => result.current.refuse(0, 'Something else is using the board.'))
    act(() => result.current.refuse(1, 'The session could not be stopped.'))
    const run = vi.fn((count: number) => count + 1)

    let answer = 0
    act(() => {
      answer = result.current.refusals.acting(run)(41)
    })
    expect(answer).toBe(42)
    expect(run).toHaveBeenCalledExactlyOnceWith(41)
    expect(result.current.refusals.text).toBeNull()
  })

  it('keeps the refusal the act itself is answered with', () => {
    const { result } = mount()
    act(() => result.current.refuse(0, 'Something else is using the board.'))
    act(() => {
      result.current.refusals.acting(() => result.current.refuse(2, 'Nothing to record.'))()
    })
    expect(result.current.refusals.text).toBe('Nothing to record.')
  })

  it('gives way to a part read that fails after it', () => {
    const { result, rerender } = mount()
    act(() => result.current.refuse(0, 'Something else is using the board.'))
    rerender({ failed: true, blocked: false })
    expect(result.current.refusals.text).toBeNull()
  })

  it('gives way to a stream that is blocked after it', () => {
    const { result, rerender } = mount()
    act(() => result.current.refuse(1, 'The session could not be stopped.'))
    rerender({ failed: false, blocked: true })
    expect(result.current.refusals.text).toBeNull()
  })

  it('shows a refusal that is newer than a standing line, until the next act', () => {
    const { result, rerender } = mount({ failed: true, blocked: true })
    act(() => result.current.refuse(0, 'Something else is using the board.'))
    rerender({ failed: true, blocked: true })
    expect(result.current.refusals.text).toBe('Something else is using the board.')

    act(() => result.current.refusals.clear())
    expect(result.current.refusals.text).toBeNull()
  })

  it('keeps one `clear` for the life of the hook', () => {
    const { result, rerender } = mount()
    const first = result.current.refusals.clear
    rerender(QUIET)
    expect(result.current.refusals.clear).toBe(first)
  })
})

describe('useBenchRefusals: a standing line that arrives is not the person’s act', () => {
  it('forgets only the refusal of a source that has `dismissRefusal` when a standing line arrives (entry 601)', () => {
    const narrow = { error: null, dismissError: vi.fn(), dismissRefusal: vi.fn() }
    const plain = { error: null, dismissError: vi.fn() }
    const { result, rerender } = renderHook(
      (lines: StandingLines) => useBenchRefusals([narrow, plain], lines),
      { initialProps: QUIET }
    )
    rerender({ failed: true, blocked: false })
    rerender({ failed: true, blocked: true })
    expect(narrow.dismissRefusal).toHaveBeenCalledTimes(2)
    expect(narrow.dismissError).not.toHaveBeenCalled()
    expect(plain.dismissError).toHaveBeenCalledTimes(2)

    // The person's acts forget everything the source holds.
    act(() => result.current.clear())
    act(() => result.current.acting(() => undefined)())
    expect(narrow.dismissError).toHaveBeenCalledTimes(2)
    expect(narrow.dismissRefusal).toHaveBeenCalledTimes(2)
  })
})
