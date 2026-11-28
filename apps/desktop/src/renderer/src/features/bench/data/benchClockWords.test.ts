// SOLUSDEV-330 P3-09: the clock words of a link (live-bench.md §6 "Topology", the clocks line,
// and a part window's footer). Pure: link rows in, the words the bench draws out.
import { describe, expect, it } from 'vitest'
import type { SessionLink, SessionLinkClock } from '../benchScreen.types'
import { clockWord, groupClocksLine } from './benchClockWords'

const HOUR_MS = 3_600_000
const DAY_MS = 24 * HOUR_MS

const clock = (extra: Partial<SessionLinkClock> = {}): SessionLinkClock => ({
  state: 'host',
  basis: 'wall',
  stamped_by: 'host',
  offset_ms: 0,
  jitter_ms: null,
  method: null,
  measured_at: null,
  ...extra
})

const link = (extra: Partial<SessionLink> = {}): SessionLink => ({
  source: 'serial:usb-adapter-a',
  device_ref: 'serial:usb-adapter-a',
  label: null,
  carrier: 'serial',
  status: 'connected',
  rate_hz: 50,
  packets: 500,
  dropped: 0,
  lost_pct: 0,
  last_at: '2026-11-19T09:00:00Z',
  resolved: true,
  brain_id: null,
  delay_ms: null,
  resets: 0,
  wraps: 0,
  clock: null,
  ...extra
})

const sinceBoot = (extra: Partial<SessionLinkClock> = {}): SessionLinkClock =>
  clock({ state: 'aligned', basis: 'since_boot', stamped_by: 'device', ...extra })
const recorded = (extra: Partial<SessionLinkClock> = {}): SessionLinkClock =>
  clock({ state: 'aligned', basis: 'recorded', stamped_by: 'unknown', ...extra })

/** The epoch milliseconds of a local wall time today, so `zero at` reads it back. */
const localAt = (h: number, m: number, s: number): number =>
  new Date(2026, 10, 19, h, m, s).getTime()

describe('clockWord', () => {
  it('reads nothing for no link and clock unknown for a link with no clock', () => {
    expect(clockWord(null)).toBeNull()
    expect(clockWord(link())).toBe('clock unknown')
  })

  it('reads clock ok for host and aligned, and words estimating and as sent', () => {
    expect(clockWord(link({ clock: clock() }))).toBe('clock ok')
    expect(clockWord(link({ clock: sinceBoot() }))).toBe('clock ok')
    expect(clockWord(link({ clock: sinceBoot({ state: 'estimating' }) }))).toBe('estimating')
    expect(clockWord(link({ clock: clock({ state: 'as_sent', stamped_by: 'device' }) }))).toBe(
      'as sent'
    )
  })
})

describe('groupClocksLine: the word', () => {
  it('reads aligned when every row is host-clocked', () => {
    expect(groupClocksLine([link({ clock: clock() }), link({ clock: clock() })])).toBe(
      'Clocks: aligned'
    )
  })

  it('reads estimating when one row is estimating, before as sent', () => {
    const rows = [
      link({ clock: clock() }),
      link({ clock: clock({ state: 'as_sent' }) }),
      link({ clock: clock({ state: 'estimating' }) })
    ]
    expect(groupClocksLine(rows)).toBe('Clocks: estimating')
  })

  it('reads as sent when one row is as sent', () => {
    const rows = [link({ clock: clock() }), link({ clock: clock({ state: 'as_sent' }) })]
    expect(groupClocksLine(rows)).toBe('Clocks: as sent')
  })

  it('reads unknown when no row has a clock, and aligned when only some have one', () => {
    expect(groupClocksLine([link(), link()])).toBe('Clocks: unknown')
    expect(groupClocksLine([])).toBe('Clocks: unknown')
    expect(groupClocksLine([link(), link({ clock: clock() })])).toBe('Clocks: aligned')
  })
})

describe('groupClocksLine: the moved rows', () => {
  it("gives one since-boot row's zero at in local time and its jitter", () => {
    const row = link({ clock: sinceBoot({ offset_ms: localAt(9, 5, 7) + 250, jitter_ms: 12.4 }) })
    expect(groupClocksLine([row])).toBe(
      'Clocks: aligned · 1 since boot · zero at 09:05:07 · ±12 ms'
    )
  })

  it("gives one recorded row's offset", () => {
    const row = link({ clock: recorded({ offset_ms: 25 * DAY_MS + 3 * HOUR_MS + 1234 }) })
    expect(groupClocksLine([row])).toBe('Clocks: aligned · 1 recorded · offset +25 d 3 h')
  })

  it('reads a negative offset with its sign', () => {
    const row = link({ clock: recorded({ offset_ms: -(2 * HOUR_MS + 5 * 60_000 + 30_000) }) })
    expect(groupClocksLine([row])).toBe('Clocks: aligned · 1 recorded · offset -2 h 5 min')
  })

  it('words offsets under a second, a minute and an hour', () => {
    const line = (ms: number): string =>
      groupClocksLine([link({ clock: recorded({ offset_ms: ms }) })])
    expect(line(400.4)).toBe('Clocks: aligned · 1 recorded · offset +400 ms')
    expect(line(-12_340)).toBe('Clocks: aligned · 1 recorded · offset -12.3 s')
    expect(line(125_000)).toBe('Clocks: aligned · 1 recorded · offset +2 min 5 s')
  })

  it('counts an estimating row as moved, with no offset while it has none', () => {
    const row = link({ clock: sinceBoot({ state: 'estimating', offset_ms: null }) })
    expect(groupClocksLine([row])).toBe('Clocks: estimating · 1 since boot')
  })

  it('gives two moved rows their counts and no offset', () => {
    const rows = [
      link({ clock: sinceBoot({ offset_ms: localAt(9, 0, 0), jitter_ms: 0.4 }) }),
      link({ clock: sinceBoot({ offset_ms: localAt(10, 0, 0) }) }),
      link({ clock: recorded({ offset_ms: DAY_MS }) })
    ]
    expect(groupClocksLine(rows)).toBe('Clocks: aligned · 2 since boot · 1 recorded')
  })

  it('shows the summed wraps and resets only when they are not zero', () => {
    const hosts = [link({ clock: clock(), wraps: 0, resets: 0 })]
    expect(groupClocksLine(hosts)).toBe('Clocks: aligned')
    const rows = [
      link({ clock: clock(), wraps: 1, resets: 0 }),
      link({ clock: clock(), wraps: 2, resets: 2 })
    ]
    expect(groupClocksLine(rows)).toBe('Clocks: aligned · 3 wraps · 2 resets')
  })

  it('draws the example line of the wireflow exactly', () => {
    const rows = [
      link({ clock: clock() }),
      link({
        clock: sinceBoot({ offset_ms: localAt(14, 2, 11), jitter_ms: 0.4 }),
        wraps: 1,
        resets: 1
      })
    ]
    expect(groupClocksLine(rows)).toBe(
      'Clocks: aligned · 1 since boot · zero at 14:02:11 · ±0.4 ms · 1 wrap · 1 reset'
    )
  })
})
