// SOLUSDEV-330 P5B-08 (spec 1.5, decision 32): the bench screen's feed of the shell's camera host.
// It feeds only once the bench's parts are known, hands over the camera parts only, the sessions
// from what is known now and the recording ones from the shown list, and leaves on unmount.
import { renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import { useAuthStore } from '../../../store/authStore'
import { useWorkspaceStore } from '../../../store/workspaceStore'
import type { BenchPart, PartView } from '../benchScreen.types'
import { useCameraHostStore } from './cameraHostStore'
import { useBenchCameraFeed, type BenchCameraFeedInput } from './useBenchCameraFeed'

const CAM = '00000000-0000-4000-8000-0000000000f1'
const IMU = '00000000-0000-4000-8000-0000000000f2'
const SESSION = '00000000-0000-4000-8000-000000000401'

const ubcfPart = (id: string, kind: BenchPart['kind']): BenchPart => ({
  partId: id,
  itemId: id,
  addedAt: 1,
  kind,
  view: { entity_id: id, name: id.slice(-2), channels: [] } as unknown as PartView
})

const ubcfSession = (recording: boolean): BenchSession => ({
  id: SESSION,
  mode: 'real',
  provider: 'local_media',
  status: 'active',
  link: 'streaming',
  label: 'cam',
  created_at: '2026-11-22T09:00:00Z',
  ended_at: null,
  device: null,
  device_ids: [],
  counts: { ingested: 0, unresolved: 0 },
  last_summary: null,
  subject: { kind: 'part', root_id: CAM, name: 'cam', part_ids: [CAM] },
  mine: true,
  recording: recording ? { run_id: 'r1', started_at: '2026-11-22T10:00:00Z' } : null
})

const ubcfInput = (change: Partial<BenchCameraFeedInput> = {}): BenchCameraFeedInput => ({
  projectId: 'p1',
  ready: true,
  parts: [ubcfPart(CAM, 'camera'), ubcfPart(IMU, 'imu')],
  known: [ubcfSession(false)],
  sessions: [ubcfSession(true)],
  sessionsRead: true,
  benchRecording: false,
  ...change
})

beforeEach(() => {
  useWorkspaceStore.getState().reset()
  useAuthStore.setState({ user: { email: 'a@example.test' } })
  useCameraHostStore.getState().reset()
})

describe('useBenchCameraFeed', () => {
  it('feeds nothing until the bench is ready', () => {
    renderHook(() => useBenchCameraFeed(ubcfInput({ ready: false })))
    expect(useCameraHostStore.getState().feed).toBeNull()
  })

  it('feeds the camera parts, the known sessions and the recording ones of the shown list', () => {
    renderHook(() => useBenchCameraFeed(ubcfInput({ benchRecording: true })))
    const { feed, onPage } = useCameraHostStore.getState()
    expect(onPage).toBe(true)
    expect(feed?.parts.map((part) => part.partId)).toEqual([CAM])
    expect([...(feed?.cameraSessions ?? [])]).toEqual([[CAM, SESSION]])
    expect([...(feed?.recordingSessions ?? [])]).toEqual([SESSION])
    expect(feed).toMatchObject({
      email: 'a@example.test',
      sessionsRead: true,
      benchRecording: true
    })
  })

  it('leaves the page when the bench unmounts', () => {
    const { unmount } = renderHook(() => useBenchCameraFeed(ubcfInput()))
    unmount()
    expect(useCameraHostStore.getState().onPage).toBe(false)
  })
})
