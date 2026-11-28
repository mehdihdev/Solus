// SOLUSDEV-330 P10-22: the robot link's shapes on the desktop (spec 1.10, 1.12, 1.13, 1.19), and
// the fixed copy of a robot computer (1.19), word for word.
import { describe, expect, it } from 'vitest'
import { LINK_ERRORS, ROBOT_LINK_COPY } from './robotLinkCopy.constants'
import {
  decodeLinkFacts,
  decodePullAnswer,
  decodeRemovedAnswer,
  decodeRobotPull,
  decodeRobotRecordings,
  decodeStreamFacts,
  isVideoCodec,
  ROBOT_FILLED_GAPS,
  robotPullActive,
  robotPullCheck,
  STREAM_FACT_CHECKS,
  streamCodecFits
} from './robotLinkWire'

const uuid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`

const FACTS = {
  late: 3,
  rejected: 1,
  fallback_reason: 'udp_silent',
  error: null,
  encoders: ['hardware', 'x264'],
  via_brain_id: uuid(7)
}

describe('decodeLinkFacts', () => {
  it('reads every P10 key of a robot link row', () => {
    expect(decodeLinkFacts({ ...FACTS, error: LINK_ERRORS[1] })).toEqual({
      facts: { ...FACTS, error: LINK_ERRORS[1] }
    })
  })

  it('keeps the error of a servo bus another program talks on (P12-10)', () => {
    const error =
      'Another program is talking on this bus on the robot computer: stop it there first.'

    expect(decodeLinkFacts({ ...FACTS, error }).facts?.error).toBe(error)
  })

  it('answers no facts for a row that carries none of the P10 keys', () => {
    expect(decodeLinkFacts({ source: 'serial:a', error: LINK_ERRORS[0] })).toEqual({})
  })

  it('reads an absent count as 0 and an absent word as null', () => {
    expect(decodeLinkFacts({ late: 2 })).toEqual({
      facts: {
        late: 2,
        rejected: 0,
        fallback_reason: null,
        error: null,
        encoders: [],
        via_brain_id: null
      }
    })
  })

  it.each([
    ['an unknown fallback word', { fallback_reason: 'udp_lost' }, 'fallback_reason', null],
    ['a negative late', { late: -1 }, 'late', 0],
    ['a fractional rejected', { rejected: 1.5 }, 'rejected', 0],
    ['5 encoders', { encoders: ['vp8', 'vp8', 'vp8', 'vp8', 'vp8'] }, 'encoders', []],
    ['an unknown encoder', { encoders: ['h265'] }, 'encoders', []],
    ['a via that is not a uuid', { via_brain_id: 'pi-4' }, 'via_brain_id', null],
    ['an error outside the closed set', { error: 'Run rm -rf now.' }, 'error', null]
  ])('drops %s and keeps every other key', (_name, bad, key, read) => {
    const decoded = decodeLinkFacts({ ...FACTS, ...bad })

    expect(decoded.facts).toEqual({ ...FACTS, [key]: read })
  })

  it('keeps 4 encoders and each of the four fallback words', () => {
    const encoders = ['vp8', 'x264', 'hardware', 'vp8']
    expect(decodeLinkFacts({ encoders }).facts?.encoders).toEqual(encoders)
    for (const word of ['udp_silent', 'udp_stopped', 'ssh_only', 'no_cipher'])
      expect(decodeLinkFacts({ fallback_reason: word }).facts?.fallback_reason).toBe(word)
  })

  it('copies the encoders list', () => {
    const encoders = ['x264']
    const decoded = decodeLinkFacts({ encoders })

    expect(decoded.facts?.encoders).not.toBe(encoders)
  })
})

describe('the codec of a stream row', () => {
  it.each(['avc1.42E01F', 'avc1.64001f', 'vp8'])('accepts %s', (codec) => {
    expect(isVideoCodec(codec)).toBe(true)
  })

  it.each(['avc1.zz0000', 'text/html', 'avc1.42E01', 'avc1.42E01F0', 'VP8', '', 7, null])(
    'refuses %s',
    (codec) => {
      expect(isVideoCodec(codec)).toBe(false)
    }
  )

  it('holds only a video row to the video codecs', () => {
    expect(streamCodecFits({ kind: 'video', codec: 'text/html' })).toBe(false)
    expect(streamCodecFits({ kind: 'video', codec: 'vp8' })).toBe(true)
    expect(streamCodecFits({ kind: 'scan', codec: 'solus.scan' })).toBe(true)
  })
})

describe('the robot computer keys of a stream row', () => {
  const check = (key: keyof typeof STREAM_FACT_CHECKS, value: unknown): boolean =>
    STREAM_FACT_CHECKS[key](value)

  it('takes each key absent, null or within its bound', () => {
    for (const key of ['brain_id', 'encoder', 'encoder_cpu_pct'] as const) {
      expect(check(key, undefined)).toBe(true)
      expect(check(key, null)).toBe(true)
    }
    expect(check('brain_id', uuid(9))).toBe(true)
    expect(check('encoder', 'x264')).toBe(true)
    expect(check('encoder_cpu_pct', 0)).toBe(true)
    expect(check('encoder_cpu_pct', 1600)).toBe(true)
  })

  it('refuses a key outside its bound', () => {
    expect(check('brain_id', 'pi-4')).toBe(false)
    expect(check('encoder', 'h265')).toBe(false)
    expect(check('encoder_cpu_pct', -0.1)).toBe(false)
    expect(check('encoder_cpu_pct', 1600.5)).toBe(false)
    expect(check('encoder_cpu_pct', Number.NaN)).toBe(false)
  })

  it('answers no facts for a P5 row', () => {
    expect(decodeStreamFacts({ clock: { basis: 'wall', stamped_by: 'host' } })).toEqual({})
  })

  it('reads a robot computer row', () => {
    const row = {
      clock: { basis: 'wall', stamped_by: 'device' },
      brain_id: uuid(4),
      encoder: 'hardware',
      encoder_cpu_pct: 12.5
    }

    expect(decodeStreamFacts(row)).toEqual({
      facts: { stamped_by: 'device', brain_id: uuid(4), encoder: 'hardware', encoder_cpu_pct: 12.5 }
    })
  })

  it('reads a device-stamped row whose other keys were left out as nulls', () => {
    expect(decodeStreamFacts({ clock: { basis: 'wall', stamped_by: 'device' } })).toEqual({
      facts: { stamped_by: 'device', brain_id: null, encoder: null, encoder_cpu_pct: null }
    })
  })
})

const PULL = {
  brain_id: uuid(5),
  state: 'pulling',
  bytes_done: 1_000_000,
  bytes_total: 340_000_000,
  segments_done: 1,
  segments_total: 12,
  stopped_reason: null,
  filled_ms: 0,
  filled_gaps: 0,
  updated_at: '2026-11-23T10:00:00Z'
}

describe('the pull: filled_gaps (K14) and the states being pulled', () => {
  it('reads filled_gaps up to its bound and refuses one past it', () => {
    expect(ROBOT_FILLED_GAPS).toBe(10_000)
    const full = { ...PULL, state: 'done', filled_ms: 4000, filled_gaps: ROBOT_FILLED_GAPS }
    expect(decodeRobotPull(full)).toEqual(full)
    expect(() => decodeRobotPull({ ...PULL, filled_gaps: ROBOT_FILLED_GAPS + 1 })).toThrow()
    expect(() => decodeRobotPull({ ...PULL, filled_gaps: -1 })).toThrow()
    expect(() => decodeRobotPull({ ...PULL, filled_gaps: undefined })).toThrow()
  })

  it('is the one check the run decoder holds the key with', () => {
    expect(robotPullCheck(PULL)).toBe(true)
    expect(robotPullCheck({ ...PULL, filled_gaps: ROBOT_FILLED_GAPS + 1 })).toBe(false)
  })

  it('says a pull is under way only while waiting, pulling, converting or filing', () => {
    const states = ['waiting', 'pulling', 'converting', 'filing', 'done', 'cancelled', 'failed']
    const moving = [...states, 'left', 'deleted'].filter((state) =>
      robotPullActive(decodeRobotPull({ ...PULL, state }))
    )
    expect(moving).toEqual(['waiting', 'pulling', 'converting', 'filing'])
    expect(robotPullActive(null)).toBe(false)
    expect(robotPullActive(undefined)).toBe(false)
  })
})

describe('decodeRobotPull', () => {
  it('reads a pull, and one whose brain_id is null', () => {
    expect(decodeRobotPull(PULL)).toEqual(PULL)
    expect(decodeRobotPull({ ...PULL, brain_id: null })).toEqual({ ...PULL, brain_id: null })
  })

  it('answers null for a run with no robot copy', () => {
    expect(decodeRobotPull(null)).toBeNull()
    expect(decodeRobotPull(undefined)).toBeNull()
  })

  it('reads every state and every stopped reason', () => {
    const states = ['waiting', 'pulling', 'converting', 'filing', 'done', 'cancelled', 'failed']
    for (const state of [...states, 'left', 'deleted'])
      expect(decodeRobotPull({ ...PULL, state })?.state).toBe(state)
    for (const reason of Object.keys(ROBOT_LINK_COPY.pull.stopped))
      expect(decodeRobotPull({ ...PULL, stopped_reason: reason })?.stopped_reason).toBe(reason)
  })

  it.each([
    ['an unknown state', { state: 'paused' }],
    ['an unknown reason', { stopped_reason: 'tired' }],
    ['a negative byte count', { bytes_done: -1 }],
    ['1,025 segments', { segments_total: 1025 }],
    ['a time with no zone', { updated_at: '2026-11-23T10:00:00' }],
    ['an unknown key', { host: 'pi-4' }],
    ['a missing key', { filled_ms: undefined }]
  ])('refuses %s', (_name, bad) => {
    expect(() => decodeRobotPull({ ...PULL, ...bad })).toThrow()
  })
})

const recording = (n: number): Record<string, unknown> => ({
  brain_id: uuid(5),
  run_id: uuid(100 + n),
  started_at: '2026-11-22T09:00:00+00:00',
  bytes: 340_000_000,
  segments: 12,
  complete: false,
  state: 'left'
})

describe('decodeRobotRecordings', () => {
  it('reads the leftovers and the others', () => {
    const answer = { recordings: [recording(1)], others: 2, others_bytes: 9_000_000 }

    expect(decodeRobotRecordings(answer)).toEqual(answer)
  })

  it('takes 64 recordings and refuses 65', () => {
    const many = (n: number): unknown => ({
      recordings: Array.from({ length: n }, (_, i) => recording(i)),
      others: 0,
      others_bytes: 0
    })

    expect(decodeRobotRecordings(many(64)).recordings).toHaveLength(64)
    expect(() => decodeRobotRecordings(many(65))).toThrow()
  })

  it.each([
    ['a null brain', { brain_id: null }],
    ['a pull state', { state: 'done' }],
    ['1,025 segments', { segments: 1025 }],
    ['an unknown key', { path: '/home/robot' }]
  ])('refuses a recording with %s', (_name, bad) => {
    const answer = { recordings: [{ ...recording(1), ...bad }], others: 0, others_bytes: 0 }

    expect(() => decodeRobotRecordings(answer)).toThrow()
  })

  it('refuses a negative others count and an answer that is not an object', () => {
    expect(() => decodeRobotRecordings({ recordings: [], others: -1, others_bytes: 0 })).toThrow()
    expect(() => decodeRobotRecordings([])).toThrow()
  })
})

describe('the answers of the pull, the cancel and the delete', () => {
  it('reads a state and a removed count', () => {
    expect(decodePullAnswer({ state: 'waiting' })).toBe('waiting')
    expect(decodeRemovedAnswer({ removed: 12 })).toBe(12)
  })

  it('refuses an unknown state, a negative count and an extra key', () => {
    expect(() => decodePullAnswer({ state: 'queued' })).toThrow()
    expect(() => decodeRemovedAnswer({ removed: -1 })).toThrow()
    expect(() => decodeRemovedAnswer({ removed: 1, host: 'pi' })).toThrow()
  })
})

describe('ROBOT_LINK_COPY', () => {
  const copy = ROBOT_LINK_COPY

  it('words the Topology line', () => {
    expect(copy.topology.line('pi-4', copy.topology.carrier.udp, 50, 0.2)).toBe(
      'pi-4: UDP 50 Hz · 0.2% lost'
    )
    expect(copy.topology.carrier).toEqual({ udp: 'UDP', ssh: 'SSH' })
    expect(copy.topology.fallback).toEqual({
      udp_silent: '· UDP did not arrive',
      udp_stopped: '· UDP stopped arriving',
      ssh_only: '· SSH only',
      no_cipher: '· SSH only: no cipher on this computer'
    })
  })

  it('words late and refused only when not 0', () => {
    expect(copy.topology.late(4)).toBe('· 4 late')
    expect(copy.topology.refused(2)).toBe('· 2 refused')
    expect(copy.topology.late(0)).toBe('')
    expect(copy.topology.refused(0)).toBe('')
  })

  it('words the video line and the CPU', () => {
    expect(copy.topology.encoder).toEqual({
      hardware: 'hardware H.264',
      x264: 'x264 (software)',
      vp8: 'VP8 (software)'
    })
    expect(copy.topology.video(['hardware', 'vp8'])).toBe('video: hardware H.264, VP8 (software)')
    expect(copy.topology.cpu(35)).toBe('· 35% CPU on the robot')
  })

  it('holds the eight link errors, word for word', () => {
    expect(LINK_ERRORS).toEqual([
      'The robot computer sent more than agreed.',
      "The robot computer's streamer stopped.",
      'The link to the robot computer was lost.',
      'Live Bench streaming is not set up on this computer.',
      "The decoder for this computer's topics could not be confined.",
      'Solus only listens to this device: its driver tried to send.',
      'Another program is talking on this bus on the robot computer: stop it there first.',
      'The Solus helper is not installed on the robot computer yet.'
    ])
  })
})

describe('ROBOT_LINK_COPY of the camera, the pull and the leftovers', () => {
  const copy = ROBOT_LINK_COPY

  it('words the camera footer', () => {
    expect(copy.camera.footer(30, 1280, 720, copy.topology.encoder.x264, 'pi-4')).toBe(
      '30 fps · 1280 x 720 · x264 (software) on pi-4'
    )
    expect(copy.camera.noEncoder('pi-4')).toBe('No video encoder on pi-4; numbers only')
  })

  it('words the pull line', () => {
    expect(copy.pull.progress(12, 340)).toBe("Pulling the robot's recording · 12 of 340 MB")
    expect(copy.pull.cancel).toBe('Cancel')
    expect(copy.pull.filled(3, 1.5)).toBe('Filled 3 gaps (1.5 s)')
    expect(copy.pull.afterWriteUp).toBe(
      "Pulled after the write-up: regenerate it to include the robot's recording"
    )
    expect(Object.keys(copy.pull.stopped).sort()).toEqual(
      [
        'run_cap',
        'total_cap',
        'disk',
        'session_cap',
        'project_cap',
        'digest',
        'unreachable',
        'converter_failed',
        'cancelled'
      ].sort()
    )
    for (const sentence of Object.values(copy.pull.stopped)) expect(sentence).toMatch(/^[A-Z].*\.$/)
  })

  it('words the leftovers and the delete confirm', () => {
    expect(copy.leftovers.line('22 Nov 2026', 'pi-4', 340)).toBe(
      'A recording from 22 Nov 2026 is still on pi-4 (340 MB)'
    )
    expect([copy.leftovers.pull, copy.leftovers.delete, copy.leftovers.keep]).toEqual([
      'Pull',
      'Delete',
      'Keep'
    ])
    expect(copy.leftovers.confirm('22 Nov 2026', 'pi-4', 340)).toBe(
      'Delete the recording from 22 Nov 2026 on pi-4 (340 MB)? It cannot be undone.'
    )
    expect(copy.leftovers.others(2, 900, 'pi-4')).toBe('2 other recordings use 900 MB on pi-4.')
  })

  it('words one gap and one other recording in the singular, the plurals unchanged', () => {
    expect(copy.pull.filled(1, 0.4)).toBe('Filled 1 gap (0.4 s)')
    expect(copy.pull.filled('1', 0.4)).toBe('Filled 1 gap (0.4 s)')
    expect(copy.pull.filled(2, 0.4)).toBe('Filled 2 gaps (0.4 s)')
    expect(copy.pull.filled(10, 1)).toBe('Filled 10 gaps (1 s)')
    expect(copy.leftovers.others(1, 12, 'Jetson Orin')).toBe(
      '1 other recording uses 12 MB on Jetson Orin.'
    )
    expect(copy.leftovers.others('1', 12, 'Jetson Orin')).toBe(
      '1 other recording uses 12 MB on Jetson Orin.'
    )
    expect(copy.leftovers.others(11, 12, 'Jetson Orin')).toBe(
      '11 other recordings use 12 MB on Jetson Orin.'
    )
  })
})
