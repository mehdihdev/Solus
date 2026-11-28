// SOLUSDEV-330 lane L1: a read of the session list settles the overlay in the very render that
// brings it, so no commit lays an entry the new list already settled over that list (the settle
// used to run in an effect after the commit, one commit late).
import { act, renderHook } from '@testing-library/react'
import { useEffect } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import {
  settledOverlay,
  useBenchSessionOverlay,
  type BenchSessionOverlay
} from './useBenchSessionOverlay'

const PROJECT = '00000000-0000-4000-8000-000000009000'
const ELBOW = '00000000-0000-4000-8000-000000000011'
const T0 = Date.parse('2026-11-19T10:00:00Z')

const BSOC_SUBJECT: NonNullable<BenchSession['subject']> = {
  kind: 'parts',
  root_id: ELBOW,
  name: 'Arm',
  part_ids: [ELBOW]
}

const bsocSession = (extra: Partial<BenchSession> = {}): BenchSession =>
  ({
    ...extra,
    id: '00000000-0000-4000-8000-000000000102',
    mode: 'real',
    status: 'active',
    link: 'streaming',
    mine: true,
    part_ids: [],
    subject: BSOC_SUBJECT,
    recording: null
  }) as BenchSession

interface BsocProps {
  polled: BenchSession[] | null
  stale: boolean
}

interface BsocRig {
  current: () => BenchSessionOverlay
  commits: (BenchSession[] | null)[]
  rerender: (props: BsocProps) => void
}

/** The hook, with every committed `sessions` recorded in order. */
function bsocMount(initial: BsocProps): BsocRig {
  const commits: (BenchSession[] | null)[] = []
  const { result, rerender } = renderHook(
    ({ polled, stale }: BsocProps) => {
      const overlay = useBenchSessionOverlay(PROJECT, polled, stale)
      useEffect(() => {
        commits.push(overlay.sessions)
      })
      return overlay
    },
    { initialProps: initial }
  )
  return { current: () => result.current, commits, rerender }
}

describe('settledOverlay without a clock', () => {
  it('settles against the list only: an old entry the list does not show yet stands', () => {
    const held = bsocSession()
    const entries = { started: [{ session: held, at: 0 }], stopped: [{ id: ELBOW, at: 0 }] }

    expect(settledOverlay(entries, null)).toBe(entries)
    expect(settledOverlay(entries, null, T0)).toEqual({ started: [], stopped: [] })
    expect(settledOverlay(entries, [{ ...held, part_ids: [ELBOW] }]).started).toEqual([])
  })
})

describe('useBenchSessionOverlay: a read settles in the render that brings it', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(T0)
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('commits the read list itself once it shows the start, never the start laid over it', () => {
    const rig = bsocMount({ polled: [], stale: false })
    const fresh = bsocSession()
    act(() => rig.current().noteStarted(fresh))
    const before = rig.commits.length

    const read = [{ ...fresh, part_ids: [ELBOW] }]
    vi.setSystemTime(T0 + 5000)
    rig.rerender({ polled: read, stale: false })

    const after = rig.commits.slice(before)
    expect(after.length).toBeGreaterThan(0)
    for (const committed of after) expect(committed).toBe(read)
  })

  it('settles at the first good read after a stale one, in that read’s render', () => {
    const fresh = bsocSession()
    const read = [{ ...fresh, part_ids: [ELBOW] }]
    const rig = bsocMount({ polled: [], stale: true })
    act(() => rig.current().noteStarted(fresh))
    rig.rerender({ polled: read, stale: true })
    const before = rig.commits.length
    expect(rig.current().sessions).not.toBe(read)

    rig.rerender({ polled: read, stale: false })

    const after = rig.commits.slice(before)
    expect(after.length).toBeGreaterThan(0)
    for (const committed of after) expect(committed).toBe(read)
  })
})
