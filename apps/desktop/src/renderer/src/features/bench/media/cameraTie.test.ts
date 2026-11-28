// SOLUSDEV-330 P5C-04 (spec 1.3, 1.4): the renderer's tie of a camera part to one of this
// computer's cameras, from the main process's answer (which cameras answer which binding) and
// Chromium's device list. Fixture answers and device lists only: no camera, no bridge.
import { describe, expect, it } from 'vitest'
import type { CameraPick } from './cameraPicks'
import type { LocalCamera } from './cameraSource'
import type { CameraStreamEntry } from './cameraStreamStore'
import {
  CT_BINDINGS_MAX,
  CT_LABEL_MAX,
  cleanLabel,
  decodeCamerasHere,
  labelKey,
  okBindings,
  partBinding,
  streamDevice,
  takenDevices,
  tieParts,
  type CameraTie,
  type CamerasHereAnswer,
  type PartBinding
} from './cameraTie'

type CttCamera = Extract<CamerasHereAnswer, { ok: true }>['cameras'][number]

const L1 = 'Desk Cam (046d:0825)'
const L2 = 'Twin (1234:5678)'
const L3 = 'Other Cam (abcd:0001)'

const cttOk = (binding: string): PartBinding => ({ kind: 'ok', binding })
const cttCam = (
  label: string | null,
  port: string,
  claims: number[],
  sameLabel = 1
): CttCamera => ({ label, port, claims, sameLabel })
const cttAnswer = (cameras: CttCamera[], unclaimed = 0): CamerasHereAnswer => ({
  ok: true,
  cameras,
  unclaimed
})
const cttDev = (deviceId: string, label: string): LocalCamera => ({ deviceId, label })
const cttPick = (deviceId: string): CameraPick => ({ deviceId, label: 'picked' })
const NONE: ReadonlySet<string> = new Set()

describe('tieParts: one camera per binding', () => {
  it('a serial camera with one device of its label is tied by serial, a stray control char too', () => {
    const answer = cttAnswer([cttCam(L1, '1-2', [0])])
    const devices = [cttDev('d3', L3), cttDev('d1', `${L1}\u0007`)]
    expect(tieParts([cttOk('SN-1')], answer, devices)).toEqual([
      { kind: 'here', deviceId: 'd1', label: L1, port: '1-2' }
    ])
  })

  it('a port-bound part is tied at its port, never by serial, whatever model sits there', () => {
    const own = tieParts([cttOk('port-3-2.1')], cttAnswer([cttCam(L1, '3-2.1', [0])]), [
      cttDev('d1', L1)
    ])
    expect(own).toEqual([{ kind: 'atPort', deviceId: 'd1', label: L1, port: '3-2.1' }])
    const [other] = tieParts([cttOk('port-3-2.1')], cttAnswer([cttCam(L3, '3-2.1', [0])]), [
      cttDev('d1', L1),
      cttDev('d3', L3)
    ])
    expect(other).toEqual({ kind: 'atPort', deviceId: 'd3', label: L3, port: '3-2.1' })
    expect(streamDevice(other, null, NONE)).toBeNull()
    expect(streamDevice(other, { deviceId: 'd3', label: L3 }, NONE)).toBe('d3')
    expect(streamDevice(other, { deviceId: 'd1', label: L3 }, NONE)).toBeNull()
  })

  it('identical cameras in two ports: each part names its port and offers both devices', () => {
    const answer = cttAnswer([cttCam(L2, '1-1', [0]), cttCam(L2, '1-2', [1])])
    const devices = [cttDev('a', L2), cttDev('b', L2)]
    expect(tieParts([cttOk('port-1-1'), cttOk('port-1-2')], answer, devices)).toEqual([
      { kind: 'twins', port: '1-1', options: ['a', 'b'] },
      { kind: 'twins', port: '1-2', options: ['a', 'b'] }
    ])
  })

  it('a binding no camera answers is absent, with the port only when it reads as one', () => {
    const bindings = [cttOk('port-3-2.1'), cttOk('SN-9'), cttOk('port-x')]
    const ties = tieParts(bindings, cttAnswer([cttCam(L1, '9-9', [3])]), [cttDev('d1', L1)])
    expect(ties).toEqual([
      { kind: 'absent', port: '3-2.1' },
      { kind: 'absent', port: null },
      { kind: 'absent', port: null }
    ])
  })

  it('nothing plugged in: absent', () => {
    expect(tieParts([cttOk('SN-1')], cttAnswer([]), [])).toEqual([{ kind: 'absent', port: null }])
  })
})

describe('tieParts: what it cannot decide', () => {
  it('two cameras answering one serial: shared, offering the devices of their labels', () => {
    const answer = cttAnswer([cttCam(L1, '1-1', [0]), cttCam(L3, '1-2', [0])])
    const devices = [cttDev('a', L1), cttDev('b', L3), cttDev('c', L2)]
    expect(tieParts([cttOk('SN-1')], answer, devices)).toEqual([
      { kind: 'shared', options: ['a', 'b'] }
    ])
    const unlabelled = cttAnswer([cttCam(null, '1-1', [0]), cttCam(null, '1-2', [0])])
    expect(tieParts([cttOk('SN-1')], unlabelled, devices)).toEqual([
      { kind: 'shared', options: ['a', 'b', 'c'] }
    ])
  })

  it('a camera two parts claim, a camera with no label, a label no device carries: cannot tell', () => {
    const both = tieParts(
      [cttOk('SN-1'), cttOk('port-1-1')],
      cttAnswer([cttCam(L1, '1-1', [0, 1])]),
      [cttDev('d1', L1)]
    )
    expect(both).toEqual([{ kind: 'cannotTell' }, { kind: 'cannotTell' }])
    const devices = [cttDev('d1', L1)]
    expect(tieParts([cttOk('SN-1')], cttAnswer([cttCam(null, '1-1', [0])]), devices)).toEqual([
      { kind: 'cannotTell' }
    ])
    expect(tieParts([cttOk('SN-1')], cttAnswer([cttCam(L3, '1-1', [0])]), devices)).toEqual([
      { kind: 'cannotTell' }
    ])
  })

  it('an answer that is not ok is unknown; no answer or no device list yet is looking', () => {
    for (const reason of ['unsupported', 'refused', 'unreadable'] as const) {
      expect(tieParts([cttOk('SN-1')], { ok: false, reason }, [])).toEqual([{ kind: 'unknown' }])
    }
    expect(tieParts([cttOk('SN-1')], null, [])).toEqual([{ kind: 'looking' }])
    expect(tieParts([cttOk('SN-1')], cttAnswer([]), null)).toEqual([{ kind: 'looking' }])
  })
})

describe('partBinding and okBindings: only the part own uvc key binds', () => {
  const keyed = (device_keys: string[]): PartBinding => partBinding({ device_keys })

  it('a part view with no device keys at all is untied, and never a crash', () => {
    // the shell keeps a camera part across pages; a view without the key list (an older or a
    // partial one) must leave the part untied, as before P5C, not break the camera host
    const bare = [{}, { device_keys: undefined }, { device_keys: null }, { device_keys: 'uvc:SN' }]
    for (const view of bare) {
      expect(partBinding(view as unknown as { device_keys: string[] })).toEqual({ kind: 'none' })
    }
  })

  it('no uvc key of its own is untied, an alias after the own ref never binds', () => {
    const bindings = [keyed(['usb:X']), keyed(['usb:X', 'uvc:port-1-2']), keyed([])]
    expect(bindings).toEqual([{ kind: 'none' }, { kind: 'none' }, { kind: 'none' }])
    expect(tieParts(bindings, null, null)).toEqual([
      { kind: 'untied' },
      { kind: 'untied' },
      { kind: 'untied' }
    ])
    expect(keyed(['uvc:port-1-2', 'usb:X'])).toEqual({ kind: 'ok', binding: 'port-1-2' })
  })

  it('a printable uvc key with a slash, a space or nothing after it cannot tell', () => {
    const bad = [keyed(['uvc:a/b']), keyed(['uvc:a b']), keyed(['uvc:'])]
    expect(bad).toEqual([{ kind: 'bad' }, { kind: 'bad' }, { kind: 'bad' }])
    expect(tieParts(bad, null, null).map((tie) => tie.kind)).toEqual([
      'cannotTell',
      'cannotTell',
      'cannotTell'
    ])
  })

  it('the 33rd ok part cannot tell, and only 32 bindings are asked', () => {
    const many = Array.from({ length: CT_BINDINGS_MAX + 1 }, (_, i) => cttOk(`SN-${i}`))
    const withNone = [{ kind: 'none' } as const, ...many]
    const first32 = Array.from({ length: CT_BINDINGS_MAX }, (_, i) => `SN-${i}`)
    expect(okBindings(withNone)).toEqual(first32)
    const ties = tieParts(withNone, null, null)
    expect(ties[0]).toEqual({ kind: 'untied' })
    expect(ties[CT_BINDINGS_MAX]).toEqual({ kind: 'looking' })
    expect(ties[CT_BINDINGS_MAX + 1]).toEqual({ kind: 'cannotTell' })
  })

  it('the name "Cam " ties by serial against Chromium label "Cam  (046d:0825)" (review r1, 1)', () => {
    // the main process trims the name before " (vid:pid)"; both sides compare with every
    // whitespace run as one space (labelKey), and what is shown stays the main label
    const answer = cttAnswer([cttCam('Cam (046d:0825)', '1-2', [0])])
    for (const label of ['Cam  (046d:0825)', 'Cam \u0001 (046d:0825)']) {
      expect(tieParts([cttOk('S1')], answer, [cttDev('d1', label)])).toEqual([
        { kind: 'here', deviceId: 'd1', label: 'Cam (046d:0825)', port: '1-2' }
      ])
    }
    expect(labelKey('Cam  (x)')).toBe(labelKey('Cam (x)'))
    expect(cleanLabel('Cam  (x)')).toBe('Cam  (x)')
  })

  it('cleanLabel keeps the first line, drops control characters, trims and bounds', () => {
    const zeroWidth = String.fromCodePoint(0x200b)
    expect(cleanLabel(` ${L1}\u0000${zeroWidth} \nsecond`)).toBe(L1)
    expect(cleanLabel('x'.repeat(CT_LABEL_MAX + 40))).toHaveLength(CT_LABEL_MAX)
  })
})

describe('streamDevice: which device the runner opens', () => {
  const here: CameraTie = { kind: 'here', deviceId: 'd1', label: L1, port: '1-2' }
  const twins: CameraTie = { kind: 'twins', port: '1-1', options: ['a', 'b'] }
  const shared: CameraTie = { kind: 'shared', options: ['a', 'b'] }

  it('a serial tie ignores a remembered pick and what others hold', () => {
    expect(streamDevice(here, null, NONE)).toBe('d1')
    expect(streamDevice(here, cttPick('zz'), new Set(['zz']))).toBe('d1')
  })

  it('twins and shared take a pick only among their options and not taken', () => {
    for (const tie of [twins, shared]) {
      expect(streamDevice(tie, null, NONE)).toBeNull()
      expect(streamDevice(tie, cttPick('b'), NONE)).toBe('b')
      expect(streamDevice(tie, cttPick('zz'), NONE)).toBeNull()
      expect(streamDevice(tie, cttPick('b'), new Set(['b']))).toBeNull()
    }
  })

  it('untied, unknown and cannotTell are P5: the pick unless another part holds it', () => {
    const p5: CameraTie[] = [{ kind: 'untied' }, { kind: 'unknown' }, { kind: 'cannotTell' }]
    for (const tie of p5) {
      expect(streamDevice(tie, null, NONE)).toBeNull()
      expect(streamDevice(tie, cttPick('zz'), NONE)).toBe('zz')
      expect(streamDevice(tie, cttPick('zz'), new Set(['zz']))).toBeNull()
    }
  })

  it('looking and absent open nothing, whatever was picked', () => {
    const shut: CameraTie[] = [{ kind: 'looking' }, { kind: 'absent', port: '1-2' }]
    for (const tie of shut) {
      expect(streamDevice(tie, null, NONE)).toBeNull()
      expect(streamDevice(tie, cttPick('zz'), NONE)).toBeNull()
    }
  })
})

describe('takenDevices: what other parts hold', () => {
  const cttEntry = (change: Partial<CameraStreamEntry>): CameraStreamEntry => ({
    // review r2 (finding 3): a later part holds its device only while it streams
    stream: { phase: 'live' } as CameraStreamEntry['stream'],
    pick: null,
    choose: () => undefined,
    forget: () => undefined,
    ...change
  })

  it('a later part device counts unless this part opens it too: then the earlier keeps it', () => {
    const entries = {
      me: cttEntry({ deviceId: 'x' }),
      later: cttEntry({ deviceId: 'x' }),
      other: cttEntry({ deviceId: 'y' })
    }
    expect(takenDevices(entries, 'me', [])).toEqual(['y'])
    expect(takenDevices(entries, 'later', ['me'])).toEqual(['x', 'y'])
  })

  it('other parts serial and port ties, every other part published device, sorted and unique', () => {
    const entries = {
      me: cttEntry({ tie: { kind: 'here', deviceId: 'own', label: L1, port: '1-1' } }),
      a: cttEntry({ tie: { kind: 'here', deviceId: 'z', label: L1, port: '1-2' } }),
      b: cttEntry({ tie: { kind: 'atPort', deviceId: 'm', label: L3, port: '1-3' } }),
      c: cttEntry({ tie: { kind: 'untied' }, deviceId: 'k' }),
      d: cttEntry({ tie: { kind: 'untied' }, deviceId: 'z' }),
      later: cttEntry({ tie: { kind: 'untied' }, deviceId: 'late' }),
      none: cttEntry({ deviceId: null })
    }
    // review r1 (findings 4, 8): a later part's device counts too, for a part not opening it
    expect(takenDevices(entries, 'me', ['c', 'd', 'none', 'gone'])).toEqual(['k', 'late', 'm', 'z'])
    expect(takenDevices(entries, 'me', ['me'])).toEqual(['k', 'late', 'm', 'z'])
    expect(takenDevices({}, 'me', [])).toEqual([])
  })
})

describe('decodeCamerasHere: the main answer is untrusted', () => {
  const good = {
    ok: true,
    cameras: [{ label: L1, port: '1-2', claims: [0, 2], sameLabel: 1 }],
    unclaimed: 3
  }
  // every malformed camera below is well formed but for the one field its name says
  const bad = (camera: Record<string, unknown>): unknown => ({
    ok: true,
    cameras: [{ label: L1, port: '1-2', claims: [0], sameLabel: 1, ...camera }],
    unclaimed: 0
  })

  it('a well formed answer passes, holding only the known fields', () => {
    const answer = decodeCamerasHere({ ...good, serial: 'SN-1' }, 3)
    expect(answer).toEqual(good)
    const extra = { ok: true, cameras: [{ ...good.cameras[0], serial: 'SN' }], unclaimed: 0 }
    expect(decodeCamerasHere(extra, 3)).toEqual({ ...extra, cameras: good.cameras })
    expect(decodeCamerasHere({ ok: false, reason: 'refused' }, 1)).toEqual({
      ok: false,
      reason: 'refused'
    })
  })

  it.each([
    ['null', null],
    ['a string', 'ok'],
    ['an array', []],
    ['no ok', { cameras: [], unclaimed: 0 }],
    ['an unknown reason', { ok: false, reason: 'nope' }],
    ['cameras not a list', { ok: true, cameras: {}, unclaimed: 0 }],
    ['a negative count', { ok: true, cameras: [], unclaimed: -1 }],
    ['a fractional count', { ok: true, cameras: [], unclaimed: 1.5 }],
    ['a bad port', bad({ port: '../x' })],
    ['no claims', bad({ claims: [] })],
    ['a claim past', bad({ claims: [3] })],
    ['claims twice', bad({ claims: [1, 1] })],
    ['claims down', bad({ claims: [2, 1] })],
    ['a label with ESC', bad({ label: 'a\u001b' })],
    ['an empty label', bad({ label: '' })],
    ['a label of a number', bad({ label: 7 })]
  ])('%s reads unreadable', (_name, raw) => {
    expect(decodeCamerasHere(raw, 3)).toEqual({ ok: false, reason: 'unreadable' })
  })

  it('more than 16 cameras reads unreadable', () => {
    const cameras = Array.from({ length: 17 }, () => ({
      label: L1,
      port: '1-2',
      claims: [0],
      sameLabel: 1
    }))
    expect(decodeCamerasHere({ ok: true, cameras, unclaimed: 0 }, 1)).toEqual({
      ok: false,
      reason: 'unreadable'
    })
  })
})
