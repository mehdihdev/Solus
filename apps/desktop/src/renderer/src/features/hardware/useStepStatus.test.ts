import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { getStepStatus, type StepStatus } from '../../lib/api/hardware'
import { useStepStatus } from './useStepStatus'

vi.mock('../../lib/api/hardware', () => ({ getStepStatus: vi.fn() }))

const A: StepStatus = { line: 'one', ok: false, done: 0, total: 2 }
const tick = (ms: number): Promise<void> =>
  act(async () => void (await vi.advanceTimersByTimeAsync(ms)))

beforeEach(() => {
  vi.useFakeTimers()
  vi.mocked(getStepStatus).mockReset().mockResolvedValue(A)
})
afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})

it('reads nothing without a step card', async () => {
  const { result } = renderHook(() => useStepStatus('p1', null))
  await tick(3000)
  expect(getStepStatus).not.toHaveBeenCalled()
  expect(result.current).toBeNull()
})

it('reads at once and then every second', async () => {
  const { result } = renderHook(() => useStepStatus('p1', 'c1'))
  await tick(0)
  expect(result.current).toEqual(A)
  await tick(2000)
  expect(getStepStatus).toHaveBeenCalledTimes(3)
  expect(getStepStatus).toHaveBeenCalledWith('p1', 'c1')
})

it('stops when the card is decided (id null) and on unmount', async () => {
  const { result, rerender, unmount } = renderHook(({ id }) => useStepStatus('p1', id), {
    initialProps: { id: 'c1' as string | null }
  })
  await tick(1000)
  rerender({ id: null })
  expect(result.current).toBeNull()
  const calls = vi.mocked(getStepStatus).mock.calls.length
  await tick(3000)
  expect(getStepStatus).toHaveBeenCalledTimes(calls)
  rerender({ id: 'c2' })
  await tick(0)
  unmount()
  const after = vi.mocked(getStepStatus).mock.calls.length
  await tick(3000)
  expect(getStepStatus).toHaveBeenCalledTimes(after)
})

it('keeps the last line when a read fails', async () => {
  const { result } = renderHook(() => useStepStatus('p1', 'c1'))
  await tick(0)
  vi.mocked(getStepStatus).mockRejectedValue(new Error('down'))
  await tick(2000)
  expect(result.current).toEqual(A)
})

it('does not read while the page is hidden', async () => {
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
  renderHook(() => useStepStatus('p1', 'c1'))
  await tick(3000)
  expect(getStepStatus).not.toHaveBeenCalled()
})

it('a null answer (the step is over) clears the line', async () => {
  const { result } = renderHook(() => useStepStatus('p1', 'c1'))
  await tick(0)
  vi.mocked(getStepStatus).mockResolvedValue(null)
  await tick(1000)
  expect(result.current).toBeNull()
})

it('reads at the interval it is given', async () => {
  renderHook(() => useStepStatus('p1', 'c1', 500))
  await tick(0)
  await tick(1500)
  expect(getStepStatus).toHaveBeenCalledTimes(4)
})
