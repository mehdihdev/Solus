// SOLUSDEV-330 P8-15: the bench's twin hook (live-bench.md §6 "Digital twin"): the roots are the
// bench's `cad` and robot items, the parts are the parts on the bench; it reads the twin when
// either changes (no poll), asks once per read for the meshes a body lacks with no refusal reason,
// fetches each ready mesh once and keeps it in memory, and names the `cad` items. It publishes no
// device id: a CAD twin's bodies move from the bench's own parts.
import { act, renderHook, waitFor, type RenderHookResult } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../../lib/api/envelope.types'
import type { BenchSession } from '../../../lib/api/resources'
import { useLiveRevisionStore } from '../../../store/liveRevisionStore'
import { getSyncMarks, type SyncMarks, type SyncPolicy } from '../../graph/sync/syncApi'
import { findingsLiveKey } from '../../graph/useFindings'
import type { BenchItem, BenchPart, PartView } from '../benchScreen.types'
import { useBenchSessionListStore } from '../data/benchSessionListStore'
import type { Twin, TwinBody, TwinMeshJson, TwinMeshRef, TwinReason } from './twin.types'
import { fetchTwinMesh, getTwin, putRunTwin, requestTwinMeshes } from './twinApi'
import {
  missingMeshes,
  TWIN_PREPARE_REREAD_MS,
  TWIN_PREPARE_REREADS,
  twinRequest,
  useBenchTwin,
  useTwinMeshes,
  useTwinSourceChanged
} from './useBenchTwin'

vi.mock('../../graph/sync/syncApi', () => ({ getSyncMarks: vi.fn() }))
const marksMock = vi.mocked(getSyncMarks)
vi.mock('./twinApi', () => ({
  getTwin: vi.fn(),
  requestTwinMeshes: vi.fn(),
  fetchTwinMesh: vi.fn(),
  putRunTwin: vi.fn()
}))
const noteTwin = vi.hoisted(() => vi.fn())
vi.mock('../layout/benchLayoutStore', () => ({
  useBenchLayoutStore: { getState: () => ({ noteTwin }) }
}))
const publish = vi.hoisted(() => vi.fn())
vi.mock('../scene/sceneDeviceIds', () => ({ publishSceneDeviceIds: publish }))

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const CAD = uuid(1)
const ROBOT = uuid(2)
const [ELBOW, WRIST] = [uuid(11), uuid(12)]
const IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]

const item = (id: string, kind: BenchItem['kind']): BenchItem => ({
  id,
  kind,
  via: 'show',
  added_at: 1
})
const part = (id: string): BenchPart => ({
  partId: id,
  itemId: ROBOT,
  addedAt: 1,
  kind: 'actuator',
  view: { entity_id: id, name: id } as PartView
})
function body(n: number, extra: Partial<TwinBody> = {}): TwinBody {
  return {
    cadNodeId: uuid(100 + n),
    name: `body ${n}`,
    rootId: CAD,
    groupId: null,
    parentBody: null,
    jointId: null,
    matrix: IDENTITY,
    bboxMinM: [0, 0, 0],
    bboxMaxM: [0.1, 0.1, 0.1],
    mesh: null,
    reason: null,
    linkedPartId: null,
    ...extra
  }
}
function twin(bodies: TwinBody[], roots: Twin['roots'] = ROOTS): Twin {
  return {
    roots,
    bodies,
    joints: [],
    groups: [],
    bindings: [],
    links: [],
    syncedAt: null,
    cut: 0,
    pinned: false
  }
}
const ROOTS: Twin['roots'] = [
  { id: CAD, name: 'Arm assembly', kind: 'cad', robotId: null, sceneModelId: null },
  { id: ROBOT, name: 'Rover', kind: 'scene_model', robotId: ROBOT, sceneModelId: uuid(3) }
]
const ready = (meshId: string): TwinMeshRef => ({
  meshId,
  key: 'k',
  status: 'ready',
  triangles: 12
})
const REFUSED: readonly TwinReason[] = [
  'connection_revoked',
  'no_geometry_here',
  'too_large',
  'too_detailed',
  'unreadable',
  'over_twin_cap'
]
const MESH: TwinMeshJson = { k: { vertices: [0, 0, 0, 1, 0, 0, 0, 1, 0] } }

const twinMock = vi.mocked(getTwin)
const requestMock = vi.mocked(requestTwinMeshes)
const fetchMock = vi.mocked(fetchTwinMesh)
const putMock = vi.mocked(putRunTwin)

interface Bench {
  items: readonly BenchItem[]
  parts: readonly BenchPart[]
}
const ITEMS = [item(CAD, 'cad'), item(ROBOT, 'robot'), item(uuid(4), 'session')]
const mount = (bench: Bench): RenderHookResult<ReturnType<typeof useBenchTwin>, Bench> =>
  renderHook((props: Bench) => useBenchTwin('p1', props.items, props.parts), {
    initialProps: bench
  })

beforeEach(() => {
  vi.clearAllMocks()
  twinMock.mockResolvedValue(twin([body(1)]))
  requestMock.mockResolvedValue({ queued: 1, ready: 0, refused: 0 })
  fetchMock.mockResolvedValue(MESH)
  putMock.mockResolvedValue({ ...twin([]), pinned: true })
})

describe('twinRequest and missingMeshes', () => {
  it('sends the cad and robot items as roots and the parts on the bench, once each', () => {
    const items = [...ITEMS, item(CAD, 'cad'), item(uuid(5), 'part'), item(uuid(6), 'scene')]
    expect(twinRequest(items, [part(ELBOW), part(WRIST), part(ELBOW)])).toEqual({
      roots: [CAD, ROBOT],
      parts: [ELBOW, WRIST]
    })
  })

  it('bounds the roots at 8 and the parts at 64', () => {
    const items = Array.from({ length: 10 }, (_, i) => item(uuid(200 + i), 'cad'))
    const parts = Array.from({ length: 70 }, (_, i) => part(uuid(300 + i)))
    const request = twinRequest(items, parts)
    expect(request.roots).toHaveLength(8)
    expect(request.parts).toHaveLength(64)
  })

  it('asks for a body with no mesh and no refusal reason, never for a refused one', () => {
    const refused = REFUSED.map((reason, i) => body(10 + i, { reason }))
    const others = [
      body(1),
      body(2, { reason: 'no_stored_geometry' }),
      body(3, { mesh: ready(uuid(50)) }),
      body(4, { mesh: { ...ready(uuid(51)), status: 'queued' }, reason: 'preparing' }),
      body(5, { reason: 'no_size' }),
      body(6, { reason: 'not_in_workspace' })
    ]
    expect(missingMeshes(twin([...others, ...refused]))).toEqual([uuid(101), uuid(102)])
  })
})

describe('useBenchTwin', () => {
  it('reads the twin with its roots and parts as sent', async () => {
    const { result } = mount({ items: ITEMS, parts: [part(ELBOW)] })
    await waitFor(() => expect(result.current.twin).not.toBeNull())
    expect(twinMock).toHaveBeenCalledWith('p1', [CAD, ROBOT], [ELBOW])
    expect(result.current.cadNames).toEqual(new Map([[CAD, 'Arm assembly']]))
  })

  it('reads again when a linked part is added, and not on a repeated render', async () => {
    const { result, rerender } = mount({ items: ITEMS, parts: [part(ELBOW)] })
    await waitFor(() => expect(result.current.twin).not.toBeNull())
    rerender({ items: [...ITEMS], parts: [part(ELBOW)] })
    expect(twinMock).toHaveBeenCalledTimes(1)
    rerender({ items: ITEMS, parts: [part(ELBOW), part(WRIST)] })
    await waitFor(() => expect(twinMock).toHaveBeenCalledTimes(2))
    expect(twinMock).toHaveBeenLastCalledWith('p1', [CAD, ROBOT], [ELBOW, WRIST])
  })
})

describe('useBenchTwin: meshes', () => {
  it('asks once for the missing meshes, never for a refused body', async () => {
    const refused = REFUSED.map((reason, i) => body(10 + i, { reason }))
    twinMock.mockResolvedValue(twin([body(1), ...refused]))
    const { rerender } = mount({ items: ITEMS, parts: [] })
    await waitFor(() => expect(requestMock).toHaveBeenCalledTimes(1))
    expect(requestMock).toHaveBeenCalledWith('p1', [uuid(101)])
    rerender({ items: [...ITEMS], parts: [] })
    await act(async () => undefined)
    expect(requestMock).toHaveBeenCalledTimes(1)
  })

  it('asks for no mesh when every body has one or a refusal', async () => {
    twinMock.mockResolvedValue(twin([body(1, { reason: 'too_large' })]))
    const { result } = mount({ items: ITEMS, parts: [] })
    await waitFor(() => expect(result.current.twin).not.toBeNull())
    expect(requestMock).not.toHaveBeenCalled()
  })

  it('says the team is busy on a 429 and asks again only at the next read', async () => {
    requestMock.mockRejectedValueOnce(new ApiError(429, 'twin_mesh_team_busy', 'busy'))
    const { result, rerender } = mount({ items: ITEMS, parts: [] })
    await waitFor(() => expect(result.current.teamBusy).toBe(true))
    rerender({ items: [...ITEMS], parts: [] })
    await act(async () => undefined)
    expect(requestMock).toHaveBeenCalledTimes(1)
    rerender({ items: ITEMS, parts: [part(ELBOW)] })
    await waitFor(() => expect(requestMock).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(result.current.teamBusy).toBe(false))
  })

  it('says nothing for another refusal of the mesh request', async () => {
    requestMock.mockRejectedValueOnce(new ApiError(429, 'twin_mesh_queue_full', 'full'))
    const { result } = mount({ items: ITEMS, parts: [] })
    await waitFor(() => expect(requestMock).toHaveBeenCalledTimes(1))
    await act(async () => undefined)
    expect(result.current.teamBusy).toBe(false)
  })

  it('fetches each ready mesh once, for its body, and keeps it', async () => {
    const [one, two] = [uuid(50), uuid(51)]
    const bodies = [
      body(1, { mesh: ready(one) }),
      body(2, { mesh: ready(one) }),
      body(3, { mesh: ready(two) })
    ]
    twinMock.mockResolvedValue(twin(bodies))
    const { result, rerender } = mount({ items: ITEMS, parts: [] })
    await waitFor(() => expect(result.current.meshes.size).toBe(2))
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(fetchMock).toHaveBeenCalledWith('p1', one, uuid(101), null)
    expect(fetchMock).toHaveBeenCalledWith('p1', two, uuid(103), null)
    rerender({ items: ITEMS, parts: [part(ELBOW)] })
    await waitFor(() => expect(twinMock).toHaveBeenCalledTimes(2))
    await act(async () => undefined)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(result.current.meshes.get(one)).toBe(MESH)
  })
})

describe('useBenchTwin: when it reads', () => {
  it('reads, asks and fetches nothing while the bench is empty, and never polls', async () => {
    vi.useFakeTimers()
    try {
      const { result } = mount({ items: [], parts: [] })
      await act(async () => vi.advanceTimersByTime(60_000))
      expect(twinMock).not.toHaveBeenCalled()
      expect(requestMock).not.toHaveBeenCalled()
      expect(fetchMock).not.toHaveBeenCalled()
      expect(result.current.twin).toBeNull()
    } finally {
      vi.useRealTimers()
    }
  })

  it('waits for the parts on the bench to be known before it reads', async () => {
    const { result, rerender } = renderHook(
      (props: { ready: boolean }) => useBenchTwin('p1', ITEMS, [part(ELBOW)], props.ready),
      { initialProps: { ready: false } }
    )
    await act(async () => undefined)
    expect(twinMock).not.toHaveBeenCalled()
    rerender({ ready: true })
    await waitFor(() => expect(result.current.twin).not.toBeNull())
    expect(twinMock).toHaveBeenCalledTimes(1)
    expect(twinMock).toHaveBeenCalledWith('p1', [CAD, ROBOT], [ELBOW])
  })

  it('reads once, with no poll, while the bench stands still', async () => {
    requestMock.mockResolvedValue({ queued: 0, ready: 0, refused: 0 })
    const { result } = mount({ items: ITEMS, parts: [] })
    await waitFor(() => expect(result.current.twin).not.toBeNull())
    vi.useFakeTimers()
    try {
      await act(async () => vi.advanceTimersByTime(60_000))
      expect(twinMock).toHaveBeenCalledTimes(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it('notes the twin window when the read has a root, and its leaving when it has none', async () => {
    const { result, rerender } = mount({ items: ITEMS, parts: [] })
    await waitFor(() => expect(result.current.twin).not.toBeNull())
    expect(noteTwin).toHaveBeenLastCalledWith(expect.any(Number))
    twinMock.mockResolvedValue(twin([], []))
    rerender({ items: [item(ROBOT, 'robot')], parts: [] })
    await waitFor(() => expect(noteTwin).toHaveBeenLastCalledWith(null))
  })

  it('keeps the last twin when a read fails', async () => {
    const { result, rerender } = mount({ items: ITEMS, parts: [] })
    await waitFor(() => expect(result.current.twin).not.toBeNull())
    twinMock.mockRejectedValueOnce(new ApiError(503, 'unavailable', 'down'))
    rerender({ items: ITEMS, parts: [part(ELBOW)] })
    await waitFor(() => expect(twinMock).toHaveBeenCalledTimes(2))
    await act(async () => undefined)
    expect(result.current.twin?.roots[0].name).toBe('Arm assembly')
  })

  it('publishes no device id', async () => {
    const { result } = mount({ items: ITEMS, parts: [part(ELBOW)] })
    await waitFor(() => expect(result.current.twin).not.toBeNull())
    expect(publish).not.toHaveBeenCalled()
  })
})

describe('useBenchTwin: reload, the pin, a pinned twin meshes (P8-18)', () => {
  it('reads the twin again on reload, with the same roots and parts, and never polls', async () => {
    requestMock.mockResolvedValue({ queued: 0, ready: 0, refused: 0 })
    const { result } = mount({ items: ITEMS, parts: [part(ELBOW)] })
    await waitFor(() => expect(result.current.twin).not.toBeNull())
    act(() => result.current.reload())
    await waitFor(() => expect(twinMock).toHaveBeenCalledTimes(2))
    expect(twinMock).toHaveBeenLastCalledWith('p1', [CAD, ROBOT], [ELBOW])
    vi.useFakeTimers()
    try {
      await act(async () => vi.advanceTimersByTime(60_000))
      expect(twinMock).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it('reads nothing on reload while the bench is empty', async () => {
    const { result } = mount({ items: [], parts: [] })
    act(() => result.current.reload())
    await act(async () => undefined)
    expect(twinMock).not.toHaveBeenCalled()
  })

  it("pins the twin's roots and parts while a run of the person's own is running", async () => {
    const recording = { run_id: 'run-1', started_at: '2026-11-22T10:00:00Z' }
    const sessions = [{ id: 's1', status: 'active', mine: true, recording } as BenchSession]
    const scope = { generation: 0, projectId: 'p1', email: null }
    useBenchSessionListStore.setState({ kept: { scope, sessions, readAt: 1 } })
    try {
      mount({ items: ITEMS, parts: [part(ELBOW)] })
      await waitFor(() => expect(putMock).toHaveBeenCalledTimes(1))
      expect(putMock).toHaveBeenCalledWith('p1', 'run-1', [CAD, ROBOT], [ELBOW])
    } finally {
      useBenchSessionListStore.setState({ kept: null })
    }
  })

  it("fetches a pinned twin's meshes with the run's id", async () => {
    const pinned = { ...twin([body(1, { mesh: ready(uuid(50)) })]), pinned: true }
    const { result } = renderHook(() => useTwinMeshes('p1', pinned, 'run-1'))
    await waitFor(() => expect(result.current.size).toBe(1))
    expect(fetchMock).toHaveBeenCalledWith('p1', uuid(50), uuid(101), 'run-1')
  })
})

// The re-read while geometry is being prepared (fake timers throughout).
const MESH_ID = uuid(50)
const queued: TwinMeshRef = { ...ready(MESH_ID), status: 'queued', triangles: null }
const PREPARING = twin([body(1, { mesh: queued, reason: 'preparing' })])
const READY = twin([body(1, { mesh: ready(MESH_ID) })])
const advance = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })
const fakeTimers = () => {
  vi.useFakeTimers()
  return () => {
    vi.useRealTimers()
  }
}

describe('useBenchTwin: it reads again while geometry is on its way', () => {
  beforeEach(fakeTimers)

  it('exports its bounds: every 5 s, at most 24 times', () => {
    expect(TWIN_PREPARE_REREAD_MS).toBe(5_000)
    expect(TWIN_PREPARE_REREADS).toBe(24)
  })

  it('reads again after 5 s while a body prepares, stops when all are ready, fetches once', async () => {
    twinMock.mockResolvedValueOnce(PREPARING).mockResolvedValue(READY)
    const { result } = mount({ items: ITEMS, parts: [] })
    await advance(0)
    expect(twinMock).toHaveBeenCalledTimes(1)
    await advance(4_999)
    expect(twinMock).toHaveBeenCalledTimes(1)
    await advance(1)
    expect(twinMock).toHaveBeenCalledTimes(2)
    expect(twinMock).toHaveBeenLastCalledWith('p1', [CAD, ROBOT], [])
    await advance(60_000)
    expect(twinMock).toHaveBeenCalledTimes(2)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock).toHaveBeenCalledWith('p1', MESH_ID, uuid(101), null)
    expect(result.current.meshes.get(MESH_ID)).toBe(MESH)
    expect(requestMock).not.toHaveBeenCalled()
  })

  it('reads again for a queued mesh row with no reason (also drawn `Preparing geometry`)', async () => {
    twinMock.mockResolvedValueOnce(twin([body(1, { mesh: queued })])).mockResolvedValue(READY)
    mount({ items: ITEMS, parts: [] })
    await advance(5_000)
    expect(twinMock).toHaveBeenCalledTimes(2)
    await advance(60_000)
    expect(twinMock).toHaveBeenCalledTimes(2)
  })

  it('reads again while the team is busy alone, and stops once the ask queues nothing', async () => {
    requestMock.mockResolvedValue({ queued: 0, ready: 1, refused: 0 })
    requestMock.mockRejectedValueOnce(new ApiError(429, 'twin_mesh_team_busy', 'busy'))
    const { result } = mount({ items: ITEMS, parts: [] })
    await advance(0)
    expect(result.current.teamBusy).toBe(true)
    await advance(5_000)
    expect(twinMock).toHaveBeenCalledTimes(2)
    expect(requestMock).toHaveBeenCalledTimes(2)
    expect(result.current.teamBusy).toBe(false)
    await advance(60_000)
    expect(twinMock).toHaveBeenCalledTimes(2)
  })

  it('keeps the team line through a re-read until its ask answers', async () => {
    requestMock.mockRejectedValueOnce(new ApiError(429, 'twin_mesh_team_busy', 'busy'))
    let answer: (value: { queued: number; ready: number; refused: number }) => void = () => {}
    requestMock.mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)))
    const { result } = mount({ items: ITEMS, parts: [] })
    await advance(5_000)
    expect(requestMock).toHaveBeenCalledTimes(2)
    expect(result.current.teamBusy).toBe(true)
    await act(async () => answer({ queued: 1, ready: 0, refused: 0 }))
    expect(result.current.teamBusy).toBe(false)
  })
})

describe('useBenchTwin: the re-read stops, and leaves nothing behind', () => {
  beforeEach(fakeTimers)

  it('stops after 24 re-reads for one request', async () => {
    twinMock.mockResolvedValue(PREPARING)
    const { result } = mount({ items: ITEMS, parts: [] })
    await advance(10 * 60_000)
    expect(twinMock).toHaveBeenCalledTimes(1 + 24)
    expect(result.current.twin).toEqual(PREPARING)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('starts a new count on a change of the parts, and drops the old timer', async () => {
    twinMock.mockResolvedValue(PREPARING)
    const { rerender } = mount({ items: ITEMS, parts: [] })
    await advance(5_000)
    expect(twinMock).toHaveBeenCalledTimes(2)
    await advance(3_000)
    rerender({ items: ITEMS, parts: [part(ELBOW)] })
    await advance(0)
    expect(twinMock).toHaveBeenCalledTimes(3)
    await advance(2_000)
    expect(twinMock).toHaveBeenCalledTimes(3)
    await advance(3_000)
    expect(twinMock).toHaveBeenCalledTimes(4)
    expect(twinMock).toHaveBeenLastCalledWith('p1', [CAD, ROBOT], [ELBOW])
    await advance(10 * 60_000)
    expect(twinMock).toHaveBeenCalledTimes(2 + 1 + 24)
    expect(twinMock.mock.calls.slice(2).every(([, , parts]) => parts.length === 1)).toBe(true)
  })

  it('leaves no timer behind on unmount', async () => {
    const error = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    try {
      twinMock.mockResolvedValue(PREPARING)
      const { unmount } = mount({ items: ITEMS, parts: [] })
      await advance(0)
      unmount()
      expect(vi.getTimerCount()).toBe(0)
      await advance(60_000)
      expect(twinMock).toHaveBeenCalledTimes(1)
      expect(error).not.toHaveBeenCalled()
    } finally {
      error.mockRestore()
    }
  })

  it('never reads again when nothing is on its way', async () => {
    const refused = REFUSED.map((reason, i) => body(10 + i, { reason }))
    twinMock.mockResolvedValue(twin([body(1), body(2, { mesh: ready(MESH_ID) }), ...refused]))
    requestMock.mockResolvedValue({ queued: 0, ready: 0, refused: 0 })
    mount({ items: ITEMS, parts: [] })
    await advance(60_000)
    expect(twinMock).toHaveBeenCalledTimes(1)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('never reads a pinned twin again', async () => {
    twinMock.mockResolvedValue({ ...PREPARING, pinned: true })
    mount({ items: ITEMS, parts: [] })
    await advance(60_000)
    expect(twinMock).toHaveBeenCalledTimes(1)
  })

  it('keeps the last good twin when a re-read fails, and counts the failure', async () => {
    twinMock.mockResolvedValueOnce(PREPARING).mockRejectedValue(new ApiError(503, 'x', 'down'))
    const { result } = mount({ items: ITEMS, parts: [] })
    await advance(5_000)
    expect(twinMock).toHaveBeenCalledTimes(2)
    expect(result.current.twin).toEqual(PREPARING)
    await advance(10 * 60_000)
    expect(twinMock).toHaveBeenCalledTimes(1 + 24)
    expect(result.current.twin).toEqual(PREPARING)
  })
})

describe('useBenchTwin: meshes it has just asked for are on their way', () => {
  beforeEach(fakeTimers)
  const NEVER_MADE = twin([body(1), body(2)])
  const MADE = twin([body(1, { mesh: ready(uuid(50)) }), body(2, { mesh: ready(uuid(51)) })])

  it('reads again 5 s after an ask the server queued, until the meshes are ready', async () => {
    twinMock.mockResolvedValueOnce(NEVER_MADE).mockResolvedValue(MADE)
    const { result } = mount({ items: ITEMS, parts: [] })
    await advance(0)
    expect(requestMock).toHaveBeenCalledWith('p1', [uuid(101), uuid(102)])
    await advance(5_000)
    expect(twinMock).toHaveBeenCalledTimes(2)
    await advance(60_000)
    expect(twinMock).toHaveBeenCalledTimes(2)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(result.current.meshes.size).toBe(2)
  })

  it('reads 1 + 24 times when every ask is queued and the meshes never come', async () => {
    twinMock.mockResolvedValue(NEVER_MADE)
    mount({ items: ITEMS, parts: [] })
    await advance(10 * 60_000)
    expect(twinMock).toHaveBeenCalledTimes(1 + 24)
    expect(requestMock).toHaveBeenCalledTimes(1 + 24)
    expect(vi.getTimerCount()).toBe(0)
  })

  it('shows no team line for a queued ask, and shows it for a busy one', async () => {
    twinMock.mockResolvedValue(NEVER_MADE)
    const first = mount({ items: ITEMS, parts: [] })
    await advance(0)
    expect(requestMock).toHaveBeenCalledTimes(1)
    expect(first.result.current.teamBusy).toBe(false)
    first.unmount()
    requestMock.mockRejectedValueOnce(new ApiError(429, 'twin_mesh_team_busy', 'busy'))
    const second = mount({ items: ITEMS, parts: [] })
    await advance(0)
    expect(second.result.current.teamBusy).toBe(true)
  })

  it('does not read again by itself when the ask is refused otherwise', async () => {
    twinMock.mockResolvedValue(NEVER_MADE)
    requestMock.mockRejectedValue(new ApiError(503, 'unavailable', 'down'))
    const { result } = mount({ items: ITEMS, parts: [] })
    await advance(60_000)
    expect(twinMock).toHaveBeenCalledTimes(1)
    expect(requestMock).toHaveBeenCalledTimes(1)
    expect(result.current.teamBusy).toBe(false)
  })
})

describe('useTwinSourceChanged: the sync marks of the twin bodies (P8-34)', () => {
  const marks = (ids: string[], policy: SyncPolicy = 'tell_me'): SyncMarks => ({
    units: [
      { source_id: uuid(60), unit_key: 'doc1', at: '2026-11-20T10:00:00Z', via: 'push', policy }
    ],
    entity_ids: ids,
    more: false
  })
  const TWO = twin([body(1), body(2)])

  it('is true when any body’s CAD node is in a marked unit', async () => {
    marksMock.mockResolvedValue(marks([uuid(102)]))
    const { result } = renderHook(() => useTwinSourceChanged('p1', TWO))
    await waitFor(() => expect(result.current).toBe(true))
    expect(marksMock).toHaveBeenCalledWith('p1')
  })

  it('is false when no body is marked, and for a `nothing` unit', async () => {
    marksMock.mockResolvedValue(marks([uuid(999)]))
    const { result, rerender } = renderHook(({ t }) => useTwinSourceChanged('p1', t), {
      initialProps: { t: TWO }
    })
    await waitFor(() => expect(marksMock).toHaveBeenCalledTimes(1))
    await act(async () => undefined)
    expect(result.current).toBe(false)
    marksMock.mockResolvedValue(marks([uuid(101)], 'nothing'))
    act(() => useLiveRevisionStore.getState().bump([findingsLiveKey('p1')]))
    await waitFor(() => expect(marksMock).toHaveBeenCalledTimes(2))
    rerender({ t: TWO })
    await act(async () => undefined)
    expect(result.current).toBe(false)
  })

  it('reads again on a graph.changed frame, and reads nothing with no project', async () => {
    marksMock.mockResolvedValue(marks([]))
    const { result } = renderHook(() => useTwinSourceChanged('p1', TWO))
    await waitFor(() => expect(marksMock).toHaveBeenCalledTimes(1))
    marksMock.mockResolvedValue(marks([uuid(101)]))
    act(() => useLiveRevisionStore.getState().bump([findingsLiveKey('p1')]))
    await waitFor(() => expect(result.current).toBe(true))
    marksMock.mockClear()
    renderHook(() => useTwinSourceChanged(null, TWO))
    expect(marksMock).not.toHaveBeenCalled()
  })
})
