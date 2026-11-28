// SOLUSDEV-330 P5C review round 1 (findings 6, 7 and 10): a tie that names one camera only when
// the main process saw one camera of that label, and a confirmed port tie that also needs the
// same camera by label. Fixture answers and device lists only: no camera, no bridge.
import { describe, expect, it } from 'vitest'
import type { CameraPick } from './cameraPicks'
import type { LocalCamera } from './cameraSource'
import { decodeCamerasHere, streamDevice, tieParts, type CameraTie } from './cameraTie'

const R1_L1 = 'Desk Cam (046d:0825)'
const R1_OTHER = 'Other Cam (1111:2222)'
const R1_NONE: ReadonlySet<string> = new Set()

const r1Answer = (label: string, port: string, sameLabel: unknown, unclaimed = 0): unknown => ({
  ok: true,
  cameras: [{ label, port, claims: [0], sameLabel }],
  unclaimed
})
const r1Dev = (deviceId: string, label: string): LocalCamera => ({ deviceId, label })
const r1Tie = (binding: string, raw: unknown, devices: LocalCamera[]): CameraTie => {
  const [tie] = tieParts([{ kind: 'ok', binding }], decodeCamerasHere(raw, 1), devices)
  return tie
}

describe('a tie names one camera only when one camera present carries its label (finding 6)', () => {
  it('a serial tie with an unclaimed twin present asks, even when Chromium lists one device', () => {
    const tie = r1Tie('SER1', r1Answer(R1_L1, '1-2', 2, 1), [r1Dev('d2', R1_L1)])
    expect(tie.kind).toBe('cannotTell')
    expect(streamDevice(tie, null, R1_NONE)).toBeNull()
  })

  it('a port tie with an unclaimed twin present asks too, never atPort', () => {
    const tie = r1Tie('port-1-2', r1Answer(R1_L1, '1-2', 2, 1), [r1Dev('d2', R1_L1)])
    expect(tie.kind).toBe('cannotTell')
  })

  it('one camera of the label and one device of it still ties by serial and at the port', () => {
    const devices = [r1Dev('d1', R1_L1)]
    expect(r1Tie('SER1', r1Answer(R1_L1, '1-2', 1), devices)).toEqual({
      kind: 'here',
      deviceId: 'd1',
      label: R1_L1,
      port: '1-2'
    })
    expect(r1Tie('port-1-2', r1Answer(R1_L1, '1-2', 1), devices).kind).toBe('atPort')
  })

  it('two devices of the label are twins whatever the count says', () => {
    const devices = [r1Dev('a', R1_L1), r1Dev('b', R1_L1)]
    expect(r1Tie('port-1-2', r1Answer(R1_L1, '1-2', 2, 1), devices)).toEqual({
      kind: 'twins',
      port: '1-2',
      options: ['a', 'b']
    })
  })

  it.each([
    ['missing', undefined],
    ['zero', 0],
    ['fractional', 1.5],
    ['a string', '1'],
    ['past the cameras present', 17]
  ])('a sameLabel %s reads unreadable', (_name, sameLabel) => {
    expect(decodeCamerasHere(r1Answer(R1_L1, '1-2', sameLabel), 1)).toEqual({
      ok: false,
      reason: 'unreadable'
    })
  })

  it('a well formed sameLabel is kept', () => {
    expect(decodeCamerasHere(r1Answer(R1_L1, '1-2', 3, 2), 1)).toEqual(r1Answer(R1_L1, '1-2', 3, 2))
  })
})

describe('a confirmed port tie needs the same camera, by device and label (findings 7, 10)', () => {
  const tie: CameraTie = { kind: 'atPort', deviceId: 'd3', label: R1_OTHER, port: '3-2.1' }
  const pick = (deviceId: string, label: string): CameraPick => ({ deviceId, label })

  it('a pick of the same device id under another label asks again', () => {
    expect(streamDevice(tie, pick('d3', R1_L1), R1_NONE)).toBeNull()
  })

  it('a pick of the same device and label opens it, a raw label with a control char too', () => {
    expect(streamDevice(tie, pick('d3', R1_OTHER), R1_NONE)).toBe('d3')
    expect(streamDevice(tie, pick('d3', `${R1_OTHER}\u0007`), R1_NONE)).toBe('d3')
    expect(streamDevice(tie, pick('d3', 'Other  Cam (1111:2222)'), R1_NONE)).toBe('d3')
  })

  it('a pick of another device under the same label asks again', () => {
    expect(streamDevice(tie, pick('d1', R1_OTHER), R1_NONE)).toBeNull()
  })
})
