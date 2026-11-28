// SOLUSDEV-330 P8-16 (live-bench.md §7): the add menu's CAD rows. One read when the menu opens,
// then the menu's search through the read's `q`, debounced 250 ms, at most one read in flight.
import { act, renderHook, type RenderHookResult } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { CadNodeRow, CadNodes } from '../twin/twin.types'
import { CAD_MENU_DEBOUNCE_MS, useCadMenuRows, type CadNodesRead } from './useCadMenuRows'

const arm: CadNodeRow = { id: 'cad-arm', name: 'Arm assembly', kind: 'assembly', sourceName: 'w' }
const grip: CadNodeRow = { id: 'cad-grip', name: 'gripper', kind: 'part', sourceName: 'w' }
const answer = (nodes: CadNodeRow[]): CadNodes => ({ nodes, more: false })

interface Pending {
  resolve: (value: CadNodes) => void
  reject: (reason: unknown) => void
}

/** A read whose answers the test gives, one by one. */
function heldRead(): { read: ReturnType<typeof vi.fn<CadNodesRead>>; held: Pending[] } {
  const held: Pending[] = []
  const read = vi.fn<CadNodesRead>(
    () => new Promise<CadNodes>((resolve, reject) => held.push({ resolve, reject }))
  )
  return { read, held }
}

const wait = async (ms: number): Promise<void> => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
}

interface CadMenuProps {
  query: string
  projectId: string | null
}

const render = (
  read: CadNodesRead,
  query = '',
  projectId: string | null = 'p1'
): RenderHookResult<readonly CadNodeRow[], CadMenuProps> =>
  renderHook((props: CadMenuProps) => useCadMenuRows(props.projectId, props.query, read), {
    initialProps: { query, projectId }
  })

beforeEach(() => {
  vi.useFakeTimers()
})
afterEach(() => {
  vi.useRealTimers()
})

describe('useCadMenuRows', () => {
  it('reads once when the menu opens, with no query, and answers its rows', async () => {
    const read = vi.fn<CadNodesRead>(async () => answer([arm, grip]))
    const { result } = render(read)
    expect(result.current).toEqual([])
    await wait(0)
    expect(read).toHaveBeenCalledTimes(1)
    expect(read).toHaveBeenCalledWith('p1', '')
    expect(result.current).toEqual([arm, grip])
  })

  it('debounces the search 250 ms and sends only the last words, trimmed', async () => {
    const read = vi.fn<CadNodesRead>(async () => answer([arm]))
    const { rerender } = render(read)
    await wait(0)
    rerender({ query: 'a', projectId: 'p1' })
    await wait(100)
    rerender({ query: 'ar', projectId: 'p1' })
    await wait(100)
    rerender({ query: ' arm ', projectId: 'p1' })
    await wait(CAD_MENU_DEBOUNCE_MS - 1)
    expect(read).toHaveBeenCalledTimes(1)
    await wait(1)
    expect(read).toHaveBeenCalledTimes(2)
    expect(read).toHaveBeenLastCalledWith('p1', 'arm')
  })

  it('sends no second read for words that trim to the same query', async () => {
    const read = vi.fn<CadNodesRead>(async () => answer([arm]))
    const { rerender } = render(read)
    await wait(0)
    rerender({ query: '   ', projectId: 'p1' })
    await wait(CAD_MENU_DEBOUNCE_MS * 2)
    expect(read).toHaveBeenCalledTimes(1)
  })

  it('keeps at most one read in flight and then sends the newest words once', async () => {
    const { read, held } = heldRead()
    const { result, rerender } = render(read)
    await wait(0)
    rerender({ query: 'gr', projectId: 'p1' })
    await wait(CAD_MENU_DEBOUNCE_MS)
    rerender({ query: 'grip', projectId: 'p1' })
    await wait(CAD_MENU_DEBOUNCE_MS)
    expect(read).toHaveBeenCalledTimes(1)
    await act(async () => held[0].resolve(answer([arm, grip])))
    expect(result.current).toEqual([arm, grip])
    expect(read).toHaveBeenCalledTimes(2)
    expect(read).toHaveBeenLastCalledWith('p1', 'grip')
    await act(async () => held[1].resolve(answer([grip])))
    await wait(CAD_MENU_DEBOUNCE_MS)
    expect(read).toHaveBeenCalledTimes(2)
    expect(result.current).toEqual([grip])
  })
})

describe('useCadMenuRows: failures, no project, a closed menu', () => {
  it('answers no rows when the read fails, and reads again on the next words', async () => {
    const read = vi.fn<CadNodesRead>(async () => answer([arm]))
    const { result, rerender } = render(read)
    await wait(0)
    expect(result.current).toEqual([arm])
    read.mockRejectedValueOnce(new Error('offline'))
    rerender({ query: 'zz', projectId: 'p1' })
    await wait(CAD_MENU_DEBOUNCE_MS)
    expect(result.current).toEqual([])
    rerender({ query: 'arm', projectId: 'p1' })
    await wait(CAD_MENU_DEBOUNCE_MS)
    expect(read).toHaveBeenCalledTimes(3)
    expect(result.current).toEqual([arm])
  })

  it('reads nothing with no project open', async () => {
    const read = vi.fn<CadNodesRead>(async () => answer([arm]))
    const { result, rerender } = render(read, '', null)
    rerender({ query: 'arm', projectId: null })
    await wait(CAD_MENU_DEBOUNCE_MS * 2)
    expect(read).not.toHaveBeenCalled()
    expect(result.current).toEqual([])
  })

  it('reads nothing after the menu closed, and drops an answer that comes after', async () => {
    const { read, held } = heldRead()
    const { result, rerender, unmount } = render(read)
    await wait(0)
    rerender({ query: 'arm', projectId: 'p1' })
    const seen = result.current
    unmount()
    await act(async () => held[0].resolve(answer([arm])))
    await wait(CAD_MENU_DEBOUNCE_MS * 2)
    expect(read).toHaveBeenCalledTimes(1)
    expect(seen).toEqual([])
  })
})
