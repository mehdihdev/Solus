// SOLUSDEV-330 P8-18: pins from the bench (spec 1.14). While one of the person's own runs is
// running and the twin has a root, the bench PUTs the twin's roots and parts once, and again when
// they change, at most 16 times a run; a teammate's run is never pinned; a refusal says nothing.
// A recorded run's twin is read from its pin, and a run with no pin reads the live copy.
import { act, renderHook, waitFor, type RenderHookResult } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import type { BenchSession } from '../../../lib/api/resources'
import { useBenchSessionListStore } from '../data/benchSessionListStore'
import type { Twin } from './twin.types'
import { getRunTwin, getTwin, putRunTwin } from './twinApi'
import { useRunTwin, useTwinPin } from './useTwinPin'

vi.mock('./twinApi', () => ({ getRunTwin: vi.fn(), getTwin: vi.fn(), putRunTwin: vi.fn() }))
const putMock = vi.mocked(putRunTwin)
const pinMock = vi.mocked(getRunTwin)
const liveMock = vi.mocked(getTwin)

const CAD = 'cad-1'
const ROBOT = 'robot-1'
const PARTS = ['part-a', 'part-b']
const TWIN: Twin = {
  roots: [{ id: CAD, name: 'Arm assembly', kind: 'cad', robotId: null, sceneModelId: null }],
  bodies: [],
  joints: [],
  groups: [],
  bindings: [],
  links: [],
  syncedAt: null,
  cut: 0,
  pinned: false
}

const session = (extra: Partial<BenchSession>): BenchSession =>
  ({
    id: 'sess-1',
    status: 'active',
    mine: true,
    started_via: 'bench',
    recording: { run_id: 'run-1', started_at: '2026-11-22T10:00:00Z' },
    ...extra
  }) as BenchSession

function keep(sessions: BenchSession[], projectId = 'p1'): void {
  act(() =>
    useBenchSessionListStore.setState({
      kept: { scope: { generation: 0, projectId, email: null }, sessions, readAt: Date.now() }
    })
  )
}

interface Pin {
  roots: readonly string[]
  hasRoot: boolean
}
const pin = (initialProps: Pin): RenderHookResult<ReturnType<typeof useTwinPin>, Pin> =>
  renderHook((props: Pin) => useTwinPin('p1', props.roots, PARTS, props.hasRoot), {
    initialProps
  })

beforeEach(() => {
  vi.clearAllMocks()
  useBenchSessionListStore.setState({ kept: null })
  putMock.mockResolvedValue({ ...TWIN, pinned: true })
  pinMock.mockResolvedValue({ ...TWIN, pinned: true })
  liveMock.mockResolvedValue(TWIN)
})

describe('useTwinPin', () => {
  it('pins the twin once when a run of ones own starts, and once more when a root is added', async () => {
    const { rerender } = pin({ roots: [CAD], hasRoot: true })
    expect(putMock).not.toHaveBeenCalled()
    keep([session({})])
    await waitFor(() => expect(putMock).toHaveBeenCalledTimes(1))
    expect(putMock).toHaveBeenCalledWith('p1', 'run-1', [CAD], PARTS)
    keep([session({})])
    rerender({ roots: [CAD], hasRoot: true })
    expect(putMock).toHaveBeenCalledTimes(1)
    rerender({ roots: [CAD, ROBOT], hasRoot: true })
    await waitFor(() => expect(putMock).toHaveBeenCalledTimes(2))
    expect(putMock).toHaveBeenLastCalledWith('p1', 'run-1', [CAD, ROBOT], PARTS)
  })

  it("never pins a teammate's run, another project's list or a twin with no root", async () => {
    keep([session({ mine: false })])
    const { rerender } = pin({ roots: [CAD], hasRoot: true })
    keep([session({})], 'p2')
    rerender({ roots: [CAD, ROBOT], hasRoot: true })
    rerender({ roots: [CAD], hasRoot: false })
    keep([session({})])
    await act(async () => undefined)
    expect(putMock).not.toHaveBeenCalled()
  })

  it('pins a recording SOL started while the bench is open', async () => {
    keep([session({ started_via: 'sol', recording: null })])
    pin({ roots: [CAD], hasRoot: true })
    keep([session({ started_via: 'sol' })])
    await waitFor(() => expect(putMock).toHaveBeenCalledWith('p1', 'run-1', [CAD], PARTS))
  })

  it('sends no more than 16 pins a run, and a new run starts its own count', async () => {
    keep([session({})])
    const { rerender } = pin({ roots: ['r0'], hasRoot: true })
    for (let n = 1; n < 20; n += 1) rerender({ roots: [`r${n}`], hasRoot: true })
    await act(async () => undefined)
    expect(putMock).toHaveBeenCalledTimes(16)
    keep([session({ recording: { run_id: 'run-2', started_at: '2026-11-22T11:00:00Z' } })])
    await waitFor(() => expect(putMock).toHaveBeenCalledTimes(17))
    expect(putMock).toHaveBeenLastCalledWith('p1', 'run-2', ['r19'], PARTS)
  })

  it('says nothing about a refused pin and pins again on the next change', async () => {
    putMock.mockRejectedValueOnce(new ApiError(409, 'run_not_running', 'stopped'))
    keep([session({})])
    const { result, rerender } = pin({ roots: [CAD], hasRoot: true })
    await waitFor(() => expect(putMock).toHaveBeenCalledTimes(1))
    await act(async () => undefined)
    expect(result.current).toBeUndefined()
    rerender({ roots: [CAD, ROBOT], hasRoot: true })
    await waitFor(() => expect(putMock).toHaveBeenCalledTimes(2))
  })
})

describe('useRunTwin', () => {
  const read = (
    ready: boolean
  ): RenderHookResult<ReturnType<typeof useRunTwin>, { ready: boolean }> =>
    renderHook((props: { ready: boolean }) => useRunTwin('p1', 'run-1', PARTS, props.ready), {
      initialProps: { ready }
    })

  it("draws a recorded run's pinned twin and reads no live copy", async () => {
    const { result } = read(true)
    await waitFor(() => expect(result.current.pinned).toBe(true))
    expect(pinMock).toHaveBeenCalledWith('p1', 'run-1')
    expect(result.current.twin?.roots[0].name).toBe('Arm assembly')
    expect(liveMock).not.toHaveBeenCalled()
  })

  it("reads today's twin of the run's parts for a run with no pin", async () => {
    pinMock.mockResolvedValue(null)
    const { result } = read(true)
    await waitFor(() => expect(result.current.twin).not.toBeNull())
    expect(liveMock).toHaveBeenCalledWith('p1', [], PARTS)
    expect(result.current.pinned).toBe(false)
  })

  it('reads nothing until the run parts are known, and nothing again on a repeated render', async () => {
    const { result, rerender } = read(false)
    await act(async () => undefined)
    expect(pinMock).not.toHaveBeenCalled()
    rerender({ ready: true })
    await waitFor(() => expect(result.current.twin).not.toBeNull())
    rerender({ ready: true })
    expect(pinMock).toHaveBeenCalledTimes(1)
  })

  it('draws no twin when the pin read fails', async () => {
    pinMock.mockRejectedValue(new ApiError(503, 'unavailable', 'down'))
    const { result } = read(true)
    await act(async () => undefined)
    expect(result.current).toEqual({ twin: null, pinned: false })
    expect(liveMock).not.toHaveBeenCalled()
  })
})
