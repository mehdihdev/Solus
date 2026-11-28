// SOLUSDEV-330: the panels' row helpers, apart from the windows that draw them (a component file
// exports components only). Raw channels list the signals of a device that resolves to no part;
// a link carries a part when one of its device keys is the link's source or sits under it.
import { describe, expect, it } from 'vitest'
import type { BenchDeviceRecent } from '../../../lib/api/resources'
import type { PartView, SessionLink } from '../benchScreen.types'
import { linkCarries, rawChannelRows } from './benchPanelRows'

const bprDevice = (id: string, resolved: string | null, signals: string[]): BenchDeviceRecent =>
  ({
    device_id: id,
    resolved_entity_id: resolved,
    signals: signals.map((signal) => ({ signal, points: [] }))
  }) as unknown as BenchDeviceRecent

describe('benchPanelRows', () => {
  it('lists every signal of an unresolved device, in stream order', () => {
    const rows = rawChannelRows([
      bprDevice('uno', null, ['a0', 'a1']),
      bprDevice('imu', 'part-1', ['roll']),
      bprDevice('esp', null, ['t'])
    ])
    expect(rows).toEqual([
      { deviceId: 'uno', signal: 'a0' },
      { deviceId: 'uno', signal: 'a1' },
      { deviceId: 'esp', signal: 't' }
    ])
  })

  it('caps the raw rows at 128', () => {
    const many = Array.from({ length: 200 }, (_, i) => `s${i}`)
    expect(rawChannelRows([bprDevice('uno', null, many)])).toHaveLength(128)
  })

  it("carries a part whose device key is the link's source or under it, not a lookalike", () => {
    const link = { source: 'serial:uno' } as SessionLink
    const view = (keys: string[]): PartView => ({ device_keys: keys }) as unknown as PartView
    expect(linkCarries(link, view(['serial:uno']))).toBe(true)
    expect(linkCarries(link, view(['serial:uno/imu']))).toBe(true)
    expect(linkCarries(link, view(['serial:uno2']))).toBe(false)
    expect(linkCarries(link, view([]))).toBe(false)
  })
})
