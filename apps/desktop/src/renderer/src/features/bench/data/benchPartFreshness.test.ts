// SOLUSDEV-330 P4 fixes (D3.1): the ring's freshness, part by part, as the header's status chip
// and the picker read it (live-bench.md §3, §4). A sample from before the open connection that
// carries the part opened is from an earlier session: no data on this connection, not stopped.
import { beforeEach, describe, expect, it } from 'vitest'
import type { BenchSession } from '../../../lib/api/resources'
import type { BenchPart, PartView } from '../benchScreen.types'
import { benchPartFreshness, type BenchPartFreshness } from './benchPartFreshness'
import { benchSampleRing } from './benchSampleRing'

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const IMU = uuid(11)
const ELBOW = uuid(12)
const NOW = Date.parse('2026-11-20T10:30:00Z')
const MINUTE = 60_000
const OPENED = NOW - 2 * MINUTE

const view = (id: string, name: string): PartView =>
  ({
    entity_id: id,
    name,
    model: null,
    root_id: id,
    robot_id: null,
    robot_name: null,
    robot_in_graph: null,
    in_graph: false,
    plain: false,
    device_keys: [`usb/${name}`],
    channels: [
      {
        name: `${name}.roll`,
        unit: null,
        display: 'plot',
        range: null,
        role: null,
        declared: true,
        live: false
      }
    ],
    limits: [],
    bands: [],
    status: { kind: 'connected', at: null, session_id: null },
    subassembly: null,
    cad_node_id: null,
    truncated: false
  }) as PartView
const IMU_VIEW = view(IMU, 'imu')
const ELBOW_VIEW = view(ELBOW, 'elbow')
const VIEWS = [IMU_VIEW, ELBOW_VIEW]
const part = (partView: PartView): BenchPart => ({
  partId: partView.entity_id,
  itemId: partView.entity_id,
  addedAt: 0,
  view: partView,
  kind: 'scalar'
})
const PARTS = [part(IMU_VIEW), part(ELBOW_VIEW)]

const session = (createdAt: number, partIds: string[], n = 100): BenchSession => ({
  id: uuid(n),
  mode: 'real',
  provider: 'parts',
  status: 'active',
  link: 'connected',
  label: 'desk',
  created_at: new Date(createdAt).toISOString(),
  ended_at: null,
  device: null,
  device_ids: [],
  counts: { ingested: 0, unresolved: 0 },
  last_summary: null,
  subject: { kind: 'parts', root_id: null, name: 'desk', part_ids: [] },
  part_ids: partIds,
  links: [],
  mine: true,
  started_via: 'bench',
  recording: null
})

/** A sample of `name` that arrived at `at`, as the one realtime source hands it to the ring. */
function sample(name: string, at: number): void {
  const points = [{ timestamp: new Date(at).toISOString(), value: 1 }]
  const device = {
    device_id: `usb/${name}`,
    resolved_entity_id: null,
    signals: [{ signal: `${name}.roll`, points }]
  }
  benchSampleRing.ingest('scope', [device], at)
}

const freshness = (open: readonly BenchSession[]): BenchPartFreshness =>
  benchPartFreshness({ parts: PARTS, devices: [], open, views: VIEWS, now: NOW })

beforeEach(() => benchSampleRing.reset())

describe('benchPartFreshness', () => {
  it('reads a sample from before the carrying connection opened as no data on it', () => {
    sample('imu', NOW - 12 * MINUTE)
    const { fresh, stale } = freshness([session(OPENED, [IMU])])
    expect(stale.has(IMU)).toBe(false)
    expect(fresh.has(IMU)).toBe(false)
  })

  it('still reads data that arrived on this connection and then stopped as stale', () => {
    sample('imu', OPENED + MINUTE)
    expect(freshness([session(OPENED, [IMU])]).stale).toEqual(new Set([IMU]))
  })

  it('measures from the newest of several open connections that carry the part', () => {
    sample('imu', OPENED + MINUTE)
    const older = session(OPENED, [IMU], 100)
    const newer = session(NOW - 30_000, [IMU], 101)
    expect(freshness([older, newer]).stale.has(IMU)).toBe(false)
    expect(freshness([older]).stale.has(IMU)).toBe(true)
  })

  it('keeps the plain rule for a part no open connection carries', () => {
    sample('imu', NOW - 12 * MINUTE)
    sample('elbow', NOW - 12 * MINUTE)
    // The open connection carries the elbow only: the IMU's old data still reads stopped.
    const { stale } = freshness([session(OPENED, [ELBOW])])
    expect(stale).toEqual(new Set([IMU]))
    expect(freshness([]).stale).toEqual(new Set([IMU, ELBOW]))
  })

  it('reads a fresh sample as fresh, and a part that never sent data as neither', () => {
    sample('imu', NOW - 500)
    const { fresh, stale } = freshness([session(OPENED, [IMU, ELBOW])])
    expect(fresh).toEqual(new Set([IMU]))
    expect(stale.size).toBe(0)
  })

  it('keeps the plain rule when a session start does not parse', () => {
    sample('imu', NOW - 12 * MINUTE)
    const unreadable = { ...session(OPENED, [IMU]), created_at: 'not a time' }
    expect(freshness([unreadable]).stale).toEqual(new Set([IMU]))
  })
})
