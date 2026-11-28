// SOLUSDEV-330 P5C review round 4 (ruling R2; finding 2): a capture that ended or failed stays
// where it is. Another part that streams its device holds it against this part unless this part
// already has it: it streams it too and comes earlier, or its own capture there ended or failed.
// A tie holds its device whatever its phase; a dead pick holds nothing. Fixture entries only.
import { describe, expect, it } from 'vitest'
import type { CameraStreamEntry } from './cameraStreamStore'
import { takenDevices } from './cameraTie'
import type { CameraStreamState } from './useCameraStream'

const R4_L1 = 'Desk Cam (046d:0825)'
const R4_PICK = { deviceId: 'd', label: R4_L1 }

const r4Entry = (
  change: Partial<CameraStreamEntry>,
  phase: CameraStreamState['phase'] = 'live'
): CameraStreamEntry => ({
  stream: { phase } as CameraStreamState,
  pick: null,
  choose: () => undefined,
  forget: () => undefined,
  ...change
})

describe('a part dead on its device stays on it (R2, exception b)', () => {
  it.each(['ended', 'failed'] as const)(
    'an earlier part streams d; this later part %s on d: nothing taken',
    (phase) => {
      const entries = { A: r4Entry({ deviceId: 'd' }), B: r4Entry({ deviceId: 'd' }, phase) }
      expect(takenDevices(entries, 'B', ['A'])).toEqual([])
    }
  )

  it.each(['ended', 'failed'] as const)(
    'an earlier part with no device yet would open d; this later part %s on d: nothing taken',
    (phase) => {
      const entries = {
        A: r4Entry({ deviceId: null, pick: R4_PICK }),
        B: r4Entry({ deviceId: 'd' }, phase)
      }
      expect(takenDevices(entries, 'B', ['A'])).toEqual([])
    }
  )

  it.each(['ended', 'failed'] as const)(
    'a later part streams d; this earlier part %s on d: nothing taken',
    (phase) => {
      const entries = { E: r4Entry({ deviceId: 'd' }, phase), L: r4Entry({ deviceId: 'd' }) }
      expect(takenDevices(entries, 'E', [])).toEqual([])
    }
  )

  it('a later part streaming d still yields to an earlier part streaming it (unchanged)', () => {
    const entries = {
      A: r4Entry({ deviceId: 'd' }, 'opening'),
      B: r4Entry({ deviceId: 'd' }, 'opening')
    }
    expect(takenDevices(entries, 'B', ['A'])).toEqual(['d'])
    expect(takenDevices(entries, 'A', [])).toEqual([])
  })

  it('a part dead on another device e still finds d held by a part streaming d', () => {
    const entries = { A: r4Entry({ deviceId: 'd' }), B: r4Entry({ deviceId: 'e' }, 'failed') }
    expect(takenDevices(entries, 'B', ['A'])).toEqual(['d'])
    expect(takenDevices(entries, 'B', [])).toEqual(['d'])
  })

  it('a dead part holds nothing against another part, earlier or later (V3 stands)', () => {
    const dead = { E: r4Entry({ deviceId: 'd' }, 'failed'), L: r4Entry({ deviceId: null }) }
    expect(takenDevices(dead, 'L', ['E'])).toEqual([])
    expect(takenDevices(dead, 'L', [])).toEqual([])
  })
})

describe('a tie holds its device whatever its phase; a dead pick does not (finding 2)', () => {
  it.each(['failed', 'ended'] as const)('a serial tie to d, %s: d is taken', (phase) => {
    const tie = { kind: 'here', deviceId: 'd', label: R4_L1, port: '1-2' } as const
    const entries = {
      T: r4Entry({ tie, deviceId: 'd' }, phase),
      P: r4Entry({ deviceId: null, pick: R4_PICK })
    }
    expect(takenDevices(entries, 'P', ['T'])).toEqual(['d'])
    expect(takenDevices(entries, 'P', [])).toEqual(['d'])
  })

  it.each(['failed', 'ended'] as const)('a pick of d, %s: d is not taken', (phase) => {
    const entries = {
      T: r4Entry({ pick: R4_PICK, deviceId: 'd' }, phase),
      P: r4Entry({ deviceId: null, pick: R4_PICK })
    }
    expect(takenDevices(entries, 'P', ['T'])).toEqual([])
    expect(takenDevices(entries, 'P', [])).toEqual([])
  })
})
