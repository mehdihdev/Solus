// SOLUSDEV-330 P10-25: the leftover recordings a robot computer still holds (spec 1.12, 1.13 R1;
// decision 41, 10.7 "Caps, never auto-delete"). R1 is read once per session that has a connected
// robot computer, again only on the person's own act; a refusal (a teammate's 404, a link not
// live yet) shows nothing and is not retried. Sizes and dates are the server's, written as words.
import { act, renderHook, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { ApiClient } from '../../../lib/api/client'
import { ApiError } from '../../../lib/api/envelope.types'
import type { SessionLink } from '../benchScreen.types'
import type { BenchLinkRow } from '../data/benchLinkRows'
import {
  robotComputerNames,
  robotLinkSessions,
  robotRecordingDate,
  robotRecordingMb,
  useRobotAct,
  useRobotRecordings
} from './useRobotRecordings'

describe('useRobotAct', () => {
  it('runs one call at a time, the person’s, and reports done after a success only', async () => {
    let settle: (value: unknown) => void = () => undefined
    const call = vi.fn(() => new Promise((resolve) => (settle = resolve)))
    const onDone = vi.fn()
    const { result } = renderHook(() => useRobotAct(onDone))
    act(() => result.current.run(call))
    act(() => result.current.run(call))
    expect(call).toHaveBeenCalledTimes(1)
    expect(result.current.busy).toBe(true)
    await act(async () => {
      settle('ok')
      await Promise.resolve()
    })
    expect(result.current.busy).toBe(false)
    expect(onDone).toHaveBeenCalledTimes(1)
    expect(result.current.refusal).toBeNull()
  })

  it("keeps a refusal's sentence, bounded, and reports nothing done", async () => {
    const onDone = vi.fn()
    const { result } = renderHook(() => useRobotAct(onDone))
    const long = 'x'.repeat(400)
    await act(async () => {
      result.current.run(() => Promise.reject(new ApiError(409, 'pull_in_flight', long)))
      await Promise.resolve()
    })
    expect(result.current.refusal).toBe('x'.repeat(300))
    expect(onDone).not.toHaveBeenCalled()
    await act(async () => {
      result.current.run(() => Promise.reject('not an error'))
      await Promise.resolve()
    })
    expect(result.current.refusal).toBe('')
  })
})

const ORIN = '11111111-1111-4111-8111-111111111111'
const PI = '22222222-2222-4222-8222-222222222222'
const RUN = '33333333-3333-4333-8333-333333333333'
const MIB = 1024 * 1024

const link = (extra: Partial<SessionLink> = {}): SessionLink => ({
  source: 'ssh:SHA256:orin',
  device_ref: 'ssh:SHA256:orin',
  label: 'Jetson Orin',
  carrier: 'udp',
  status: 'connected',
  rate_hz: 200,
  packets: 10,
  dropped: 0,
  lost_pct: 0,
  last_at: '2026-11-23T10:00:00Z',
  resolved: true,
  brain_id: ORIN,
  delay_ms: null,
  resets: 0,
  wraps: 0,
  clock: null,
  ...extra
})
const row = (sessionId: string, extra: Partial<SessionLink> = {}): BenchLinkRow => ({
  sessionId,
  mine: true,
  link: link(extra)
})

const ANSWER = {
  recordings: [
    {
      brain_id: ORIN,
      run_id: RUN,
      started_at: '2026-11-22T09:00:00Z',
      bytes: 340 * MIB,
      segments: 12,
      complete: true,
      state: 'left'
    }
  ],
  others: 2,
  others_bytes: 50 * MIB
}

/** A typed client whose `request` answers through `answer` and records every path asked. */
function fakeClient(answer: (path: string) => Promise<unknown>): {
  client: ApiClient
  paths: string[]
} {
  const paths: string[] = []
  const request = vi.fn((path: string) => {
    paths.push(path)
    return answer(path)
  })
  return { client: { request } as unknown as ApiClient, paths }
}

describe('robotRecordingMb', () => {
  it('writes MB of 1,048,576 bytes: whole from 10, one decimal below', () => {
    expect(robotRecordingMb(340 * MIB)).toBe('340')
    expect(robotRecordingMb(5_000_000)).toBe('4.8')
    expect(robotRecordingMb(0)).toBe('0')
    expect(robotRecordingMb(10.4 * MIB)).toBe('10')
  })
})

describe('robotRecordingDate', () => {
  it('writes the day, the month and the local time', () => {
    const at = new Date('2026-11-22T09:00:00Z')
    const hh = String(at.getHours()).padStart(2, '0')
    const mm = String(at.getMinutes()).padStart(2, '0')
    expect(robotRecordingDate('2026-11-22T09:00:00Z')).toBe(
      `${at.getDate()} ${['Oct', 'Nov', 'Dec'][at.getMonth() - 9]} ${hh}:${mm}`
    )
  })

  it('answers an unreadable instant as it came', () => {
    expect(robotRecordingDate('not a date')).toBe('not a date')
  })
})

describe('robotComputerNames and robotLinkSessions', () => {
  it('names each connected robot computer by its label, else its ref', () => {
    const rows = [
      row('s1'),
      row('s1', {
        brain_id: PI,
        label: null,
        source: 'ssh:SHA256:pi',
        device_ref: 'ssh:SHA256:pi'
      }),
      row('s2', { brain_id: null, carrier: 'serial', device_ref: 'serial:ttyACM0' })
    ]
    expect([...robotComputerNames(rows)]).toEqual([
      [ORIN, 'Jetson Orin'],
      [PI, 'ssh:SHA256:pi']
    ])
  })

  it('lists each session with a connected robot computer once, in order', () => {
    const rows = [
      row('s2'),
      row('s1', { status: 'unreachable' }),
      row('s3', { carrier: 'serial', device_ref: 'serial:ttyACM0' }),
      row('s2', { brain_id: PI }),
      row('s4', { carrier: 'ssh' })
    ]
    expect(robotLinkSessions(rows)).toEqual(['s2', 's4'])
  })
})

describe('useRobotRecordings', () => {
  it('reads R1 once for a session and answers what the server sent', async () => {
    const { client, paths } = fakeClient(() => Promise.resolve(ANSWER))
    const { result, rerender } = renderHook(
      ({ ids }: { ids: string[] }) => useRobotRecordings('p', ids, client),
      { initialProps: { ids: ['s1'] } }
    )
    await waitFor(() => expect(result.current.bySession.get('s1')?.recordings).toHaveLength(1))
    rerender({ ids: ['s1'] })
    rerender({ ids: ['s1'] })
    expect(paths).toEqual(['/projects/p/bench/sessions/s1/robot-recordings'])
    expect(result.current.bySession.get('s1')?.others).toBe(2)
  })

  it('reads a session that joins once, and drops one that left', async () => {
    const { client, paths } = fakeClient(() => Promise.resolve(ANSWER))
    const { result, rerender } = renderHook(
      ({ ids }: { ids: string[] }) => useRobotRecordings('p', ids, client),
      { initialProps: { ids: ['s1'] } }
    )
    await waitFor(() => expect(result.current.bySession.has('s1')).toBe(true))
    rerender({ ids: ['s2'] })
    await waitFor(() => expect(result.current.bySession.has('s2')).toBe(true))
    expect(result.current.bySession.has('s1')).toBe(false)
    expect(paths).toHaveLength(2)
  })

  it('shows nothing for a 404 (a teammate) and never asks again by itself', async () => {
    const { client, paths } = fakeClient(() =>
      Promise.reject(new ApiError(404, 'not_found', 'Not found.'))
    )
    const { result, rerender } = renderHook(
      ({ ids }: { ids: string[] }) => useRobotRecordings('p', ids, client),
      { initialProps: { ids: ['s1'] } }
    )
    await waitFor(() => expect(paths).toHaveLength(1))
    rerender({ ids: ['s1'] })
    await act(async () => {
      await Promise.resolve()
    })
    expect(result.current.bySession.size).toBe(0)
    expect(paths).toHaveLength(1)
  })

  it('shows nothing for a malformed answer', async () => {
    const { client } = fakeClient(() => Promise.resolve({ ...ANSWER, others: -1 }))
    const { result } = renderHook(() => useRobotRecordings('p', ['s1'], client))
    await act(async () => {
      await Promise.resolve()
    })
    expect(result.current.bySession.size).toBe(0)
  })

  it('reads again only when asked (the person acted)', async () => {
    let answer: unknown = ANSWER
    const { client, paths } = fakeClient(() => Promise.resolve(answer))
    const { result } = renderHook(() => useRobotRecordings('p', ['s1'], client))
    await waitFor(() => expect(result.current.bySession.has('s1')).toBe(true))
    answer = { recordings: [], others: 0, others_bytes: 0 }
    act(() => result.current.reread('s1'))
    await waitFor(() => expect(result.current.bySession.get('s1')?.recordings).toEqual([]))
    expect(paths).toHaveLength(2)
  })

  it('sets nothing after it is gone (unmounted while R1 was answering)', async () => {
    let resolve: (value: unknown) => void = () => undefined
    const { client } = fakeClient(() => new Promise((r) => (resolve = r)))
    const { result, unmount } = renderHook(() => useRobotRecordings('p', ['s1'], client))
    unmount()
    await act(async () => {
      resolve(ANSWER)
      await Promise.resolve()
    })
    expect(result.current.bySession.size).toBe(0)
  })
})
