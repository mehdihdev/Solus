// SOLUSDEV-330 P5B-08: the rail's sign while a kept camera runs off the Live Bench page (spec 1.5;
// workspace-navigation.md "The camera host is the shell's"). The words count only the cameras kept
// under the current feed that are opening or live; on the page, or under a stale feed, none.
import { renderHook } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { workspaceSessionGeneration } from '../../graph/workspaceSession'
import { BENCH_COPY } from '../benchCopy.constants'
import { useCameraOnAwayTitle } from './cameraAwayTitle'
import { useCameraHostStore, type CameraHostFeed } from './cameraHostStore'
import { useCameraStreamStore, type CameraStreamEntry } from './cameraStreamStore'

const CAT_PART = 'cam-1'

const catFeed = (generation: number): CameraHostFeed => ({
  generation,
  projectId: 'p1',
  email: null,
  parts: [],
  cameraSessions: new Map(),
  sessionsRead: true,
  recordingSessions: new Set(),
  benchRecording: false
})

function catKeep(onPage: boolean, generation: number): void {
  useCameraHostStore.setState({
    feed: catFeed(generation),
    onPage,
    kept: new Map([[CAT_PART, 's1']])
  })
  const live = { stream: { phase: 'live' } } as unknown as CameraStreamEntry
  useCameraStreamStore.setState({ entries: { [CAT_PART]: live } })
}

afterEach(() => {
  useCameraHostStore.getState().reset()
  useCameraStreamStore.setState({ entries: {} })
})

describe('useCameraOnAwayTitle', () => {
  it('reads nothing with no camera kept', () => {
    const { result } = renderHook(() => useCameraOnAwayTitle())
    expect(result.current).toBeNull()
  })

  it('counts a live camera kept off the page under the current feed', () => {
    catKeep(false, workspaceSessionGeneration())
    const { result } = renderHook(() => useCameraOnAwayTitle())
    expect(result.current).toBe(BENCH_COPY.camera.onAway(1))
  })

  it('reads nothing on the page, or under a stale feed', () => {
    catKeep(true, workspaceSessionGeneration())
    expect(renderHook(() => useCameraOnAwayTitle()).result.current).toBeNull()
    catKeep(false, workspaceSessionGeneration() + 1)
    expect(renderHook(() => useCameraOnAwayTitle()).result.current).toBeNull()
  })
})
