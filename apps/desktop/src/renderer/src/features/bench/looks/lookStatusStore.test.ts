// SOLUSDEV-330 P7-17: the looks of the bench's sessions by camera part (spec 1.17,
// live-bench.md Appendix C). Fed from the session list the bench already reads; a session whose
// looks do not decode is skipped; each list makes a new map.
import { act, renderHook } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import {
  useCameraLooks,
  useFeedLookStatus,
  useLookStatusStore,
  type CameraLooks
} from './lookStatusStore'

const CAM_A = '00000000-0000-4000-8000-0000000000c1'
const CAM_B = '00000000-0000-4000-8000-0000000000c2'
const CAM_C = '00000000-0000-4000-8000-0000000000c3'
const CAM_D = '00000000-0000-4000-8000-0000000000c4'

const LOOKS = {
  used: 2,
  cap: 40,
  cadence_s: 5,
  test_running: false,
  in_flight: null,
  watching: null,
  watching_until: null,
  last_at: null,
  note: null
}

function session(id: string, parts: string[], extra: Partial<BenchSession> = {}): BenchSession {
  return {
    id,
    mode: 'real',
    provider: 'local_media',
    status: 'active',
    link: 'connected',
    label: 'Cameras',
    created_at: '2026-11-22T10:00:00Z',
    ended_at: null,
    device: null,
    device_ids: [],
    counts: { ingested: 0, unresolved: 0 },
    last_summary: null,
    subject: { kind: 'parts', root_id: null, name: 'Cameras', part_ids: parts },
    mine: true,
    looks: LOOKS,
    model_calls: { look: 2, narrator: 1 },
    ...extra
  } as BenchSession
}

const byCamera = (): ReadonlyMap<string, CameraLooks> => useLookStatusStore.getState().byCamera

afterEach(() => {
  act(() => useLookStatusStore.getState().setFrom(null))
})

describe('useLookStatusStore.setFrom', () => {
  it('keys a session by the camera a look reads, with its model calls summed', () => {
    useLookStatusStore
      .getState()
      .setFrom([session('s1', [CAM_A, CAM_B], { looks: { ...LOOKS, in_flight: CAM_B } })])
    expect([...byCamera().keys()]).toEqual([CAM_B])
    expect(byCamera().get(CAM_B)).toEqual({
      looks: expect.objectContaining({ inFlight: CAM_B, used: 2 }),
      calls: 3
    })
  })

  it('keys a session by the camera a watch reads when no look is in flight', () => {
    const looks = { ...LOOKS, watching: CAM_A, watching_until: '2026-11-22T10:01:00Z' }
    useLookStatusStore.getState().setFrom([session('s1', [CAM_A, CAM_B], { looks })])
    expect([...byCamera().keys()]).toEqual([CAM_A])
  })

  it('keys a session by every camera of its subject when it reads none', () => {
    useLookStatusStore.getState().setFrom([session('s1', [CAM_A, CAM_B])])
    expect([...byCamera().keys()].sort()).toEqual([CAM_A, CAM_B])
  })

  it('skips a session whose looks or model calls do not decode and keeps the others', () => {
    useLookStatusStore
      .getState()
      .setFrom([
        session('bad', [CAM_A], { looks: { ...LOOKS, used: 41 } }),
        session('calls', [CAM_B], { model_calls: { look: -1 } }),
        session('none', [CAM_D], { looks: null }),
        session('good', [CAM_C])
      ])
    expect([...byCamera().keys()]).toEqual([CAM_C])
  })

  it('reads no calls for a session with no model_calls', () => {
    useLookStatusStore.getState().setFrom([session('s1', [CAM_A], { model_calls: undefined })])
    expect(byCamera().get(CAM_A)?.calls).toBe(0)
  })

  it('empties the map on null', () => {
    useLookStatusStore.getState().setFrom([session('s1', [CAM_A])])
    useLookStatusStore.getState().setFrom(null)
    expect(byCamera().size).toBe(0)
  })

  it('makes a new map on each call and leaves the old one unchanged', () => {
    useLookStatusStore.getState().setFrom([session('s1', [CAM_A])])
    const first = byCamera()
    useLookStatusStore.getState().setFrom([session('s2', [CAM_B])])
    expect(byCamera()).not.toBe(first)
    expect([...first.keys()]).toEqual([CAM_A])
    expect([...byCamera().keys()]).toEqual([CAM_B])
  })

  it('keeps the first session that names a camera', () => {
    useLookStatusStore
      .getState()
      .setFrom([
        session('s1', [CAM_A], { looks: { ...LOOKS, used: 1 } }),
        session('s2', [CAM_A], { looks: { ...LOOKS, used: 7 } })
      ])
    expect(byCamera().get(CAM_A)?.looks.used).toBe(1)
  })
})

describe('useFeedLookStatus and useCameraLooks', () => {
  it('feeds each new list and answers null for a camera no session names', () => {
    const { rerender } = renderHook(({ list }) => useFeedLookStatus(list), {
      initialProps: { list: [session('s1', [CAM_A])] as BenchSession[] | null }
    })
    const camA = renderHook(() => useCameraLooks(CAM_A))
    const camB = renderHook(() => useCameraLooks(CAM_B))
    expect(camA.result.current?.looks.used).toBe(2)
    expect(camB.result.current).toBeNull()
    act(() => rerender({ list: [session('s2', [CAM_B])] }))
    camA.rerender()
    camB.rerender()
    expect(camA.result.current).toBeNull()
    expect(camB.result.current?.calls).toBe(3)
  })

  it('empties the map when the feeding screen unmounts', () => {
    const { unmount } = renderHook(() => useFeedLookStatus([session('s1', [CAM_A])]))
    expect(byCamera().size).toBe(1)
    unmount()
    expect(byCamera().size).toBe(0)
  })
})
