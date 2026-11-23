import { renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import { getBoard } from '../../../lib/api/hardware'
import { useBoardBrain } from './useBoardBrain'

vi.mock('../../../lib/api/hardware', () => ({ getBoard: vi.fn() }))

describe('useBoardBrain', () => {
  beforeEach(() => {
    vi.mocked(getBoard).mockReset()
  })

  it('loads, then returns the panel data', async () => {
    const data = { board: { part_id: 'b1' } }
    vi.mocked(getBoard).mockResolvedValue(data as never)
    const { result } = renderHook(() => useBoardBrain('p1', 'b1'))
    expect(result.current.status).toBe('loading')
    await waitFor(() => expect(result.current.status).toBe('ready'))
    expect(result.current.data).toBe(data)
    expect(getBoard).toHaveBeenCalledWith('p1', 'b1')
  })

  it('reports a 404 as missing, not as an error', async () => {
    vi.mocked(getBoard).mockRejectedValue(new ApiError(404, 'not_found', 'No such board.'))
    const { result } = renderHook(() => useBoardBrain('p1', 'b1'))
    await waitFor(() => expect(result.current.status).toBe('missing'))
    expect(result.current.data).toBeNull()
  })

  it('reports any other failure with its message', async () => {
    vi.mocked(getBoard).mockRejectedValue(new Error('boom'))
    const { result } = renderHook(() => useBoardBrain('p1', 'b1'))
    await waitFor(() => expect(result.current.status).toBe('error'))
    expect(result.current.error).toBe('boom')
  })

  it('refetches for another part and drops the old data', async () => {
    vi.mocked(getBoard).mockResolvedValue({ board: {} } as never)
    const { result, rerender } = renderHook(({ id }) => useBoardBrain('p1', id), {
      initialProps: { id: 'b1' }
    })
    await waitFor(() => expect(result.current.status).toBe('ready'))
    rerender({ id: 'b2' })
    expect(result.current.status).toBe('loading')
    await waitFor(() => expect(getBoard).toHaveBeenCalledWith('p1', 'b2'))
  })
})
