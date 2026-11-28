// SOLUSDEV-330 P5C review round 2 (findings 1 and 3): what other parts hold. An earlier part
// that has not opened a device yet holds the device it would open with nothing taken; a later
// part holds its device only while its capture is opening or live. Fixture entries only.
import { describe, expect, it } from 'vitest'
import type { CameraStreamEntry } from './cameraStreamStore'
import { takenDevices } from './cameraTie'
import type { CameraStreamState } from './useCameraStream'

const R2_L1 = 'Desk Cam (046d:0825)'

const r2Entry = (
  change: Partial<CameraStreamEntry>,
  phase: CameraStreamState['phase'] = 'live'
): CameraStreamEntry => ({
  stream: { phase } as CameraStreamState,
  pick: null,
  choose: () => undefined,
  forget: () => undefined,
  ...change
})

describe('an earlier part that would open a device holds it (finding 1)', () => {
  it('an earlier part with a pick of d and no device yet holds d for a later part', () => {
    const entries = {
      A: r2Entry({
        deviceId: null,
        pick: { deviceId: 'd', label: R2_L1 },
        tie: { kind: 'untied' }
      }),
      B: r2Entry({ deviceId: null }),
      C: r2Entry({ deviceId: null })
    }
    expect(takenDevices(entries, 'B', ['A'])).toEqual(['d'])
    // not undecided either: absent deviceId reads the same
    const pending = { ...entries, A: r2Entry({ pick: { deviceId: 'd', label: R2_L1 } }) }
    expect(takenDevices(pending, 'B', ['A'])).toEqual(['d'])
  })

  it('the later part that already opens that device keeps it (nothing flips)', () => {
    const entries = {
      A: r2Entry({ deviceId: null, pick: { deviceId: 'd', label: R2_L1 } }),
      B: r2Entry({ deviceId: 'd' })
    }
    expect(takenDevices(entries, 'B', ['A'])).toEqual([])
  })

  // review r5 (finding 2): the same while the later part's open is still in flight
  it('a later part still opening d keeps it against an earlier part that would open d', () => {
    const entries = {
      A: r2Entry({ deviceId: null, pick: { deviceId: 'd', label: R2_L1 } }),
      B: r2Entry({ deviceId: 'd' }, 'opening')
    }
    expect(takenDevices(entries, 'B', ['A'])).toEqual([])
    expect(takenDevices(entries, 'A', [])).toEqual(['d'])
  })

  it('an earlier part that would open nothing holds nothing (no deadlock)', () => {
    const twins = { kind: 'twins', port: '1-2', options: ['e'] } as const
    const entries = {
      A: r2Entry({ deviceId: null, pick: { deviceId: 'd', label: R2_L1 }, tie: twins }),
      P: r2Entry({ deviceId: null, tie: { kind: 'looking' } }),
      B: r2Entry({ deviceId: null })
    }
    expect(takenDevices(entries, 'B', ['A', 'P'])).toEqual([])
  })

  it('a part not earlier never holds by its pick', () => {
    const entries = {
      B: r2Entry({ deviceId: null }),
      L: r2Entry({ deviceId: null, pick: { deviceId: 'd', label: R2_L1 } })
    }
    expect(takenDevices(entries, 'B', [])).toEqual([])
  })
})

describe('a later part whose capture ended or failed holds nothing (finding 3)', () => {
  it.each([
    ['ended', []],
    ['failed', []],
    ['live', ['d']],
    ['opening', ['d']]
  ] as const)('a later part %s', (phase, taken) => {
    const entries = { E: r2Entry({ deviceId: null }), L: r2Entry({ deviceId: 'd' }, phase) }
    expect(takenDevices(entries, 'E', [])).toEqual(taken)
  })

  // review r3 (finding 1): this pinned "an earlier part holds its device whatever its phase";
  // an earlier part's published device now counts only while its capture is opening or live
  it.each([
    ['ended', []],
    ['failed', []],
    ['live', ['d']],
    ['opening', ['d']]
  ] as const)('an earlier part %s with its device published', (phase, taken) => {
    const entries = { E: r2Entry({ deviceId: 'd' }, phase), L: r2Entry({ deviceId: null }) }
    expect(takenDevices(entries, 'L', ['E'])).toEqual(taken)
  })

  it('an earlier part with no device published still holds the one it would open', () => {
    const pick = { deviceId: 'd', label: R2_L1 }
    const entries = { E: r2Entry({ deviceId: null, pick }, 'no_pick'), L: r2Entry({}) }
    expect(takenDevices(entries, 'L', ['E'])).toEqual(['d'])
  })

  // review r4 (R2): this pinned "a later part streaming it takes it from the ended part" (['d']);
  // the ended part now stays on its device: nothing is taken from it, and it holds nothing
  it('a part whose own capture ended stays on its device while a later part streams it', () => {
    const entries = { E: r2Entry({ deviceId: 'd' }, 'ended'), L: r2Entry({ deviceId: 'd' }) }
    expect(takenDevices(entries, 'E', [])).toEqual([])
    expect(takenDevices(entries, 'L', ['E'])).toEqual([])
  })
})
